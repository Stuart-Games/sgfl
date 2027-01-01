"""Binary place-file sidecar: reads and writes script-unreachable properties
directly in the .rbxl chunk container.

Some serialized state cannot cross the Luau boundary in either direction
(NotScriptable streaming settings, CoreScript-gated RBX_* attributes,
Lighting.Technology, Workspace.CollisionGroupData, ...). The sidecar carries
that state byte-exact: `extract` pulls allowlisted values out of a downloaded
place file, and `patchFile` writes values back by re-emitting the affected
PROP chunks uncompressed (legal per the format, so no compressor is needed).

Only the chunk container (stable since ~2013) and the primitive value
encodings (String/Bool/Int32/Float32/Float64/Enum) are parsed; every other
byte is treated as opaque, so format changes elsewhere cannot break this.
All failures are loud (returned in a problems list), never silent.
"""

import base64
import struct

MAGIC = b"<roblox!\x89\xff\x0d\x0a\x1a\x0a"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"

TYPE_NAMES = {0x01: "String", 0x02: "Bool", 0x03: "Int32", 0x04: "Float32", 0x05: "Float64", 0x12: "Enum"}

# Static allowlist: (className, propertyName) -> expected typeId. The dynamic
# part of the sidecar (hidden props reported by the projection task) is merged
# on top at call time with expected typeId None (= accept any decodable).
ALLOWLIST = {
    # --- anchors (script-readable; used to validate the decoder every save) ---
    ("Workspace", "Gravity"): 0x04,
    ("Workspace", "FallenPartsDestroyHeight"): 0x04,
    ("Workspace", "AirDensity"): 0x04,
    ("Workspace", "StreamingEnabled"): 0x02,
    ("Workspace", "ModelStreamingMode"): 0x12,
    ("Workspace", "Retargeting"): 0x12,
    ("Workspace", "ClientAnimatorThrottling"): 0x12,
    # --- targets (NotScriptable — unreachable by any Luau context) ---
    ("Workspace", "StreamingMinRadius"): 0x03,
    ("Workspace", "StreamingTargetRadius"): 0x03,
    ("Workspace", "StreamOutBehavior"): 0x12,
    ("Workspace", "ModelStreamingBehavior"): 0x12,
    ("Workspace", "StreamingIntegrityMode"): 0x12,
    ("Workspace", "PhysicsSteppingMethod"): 0x12,
    ("Workspace", "TouchesUseCollisionGroups"): 0x02,
    ("Workspace", "TouchEventsUseCollisionGroups"): 0x12,  # tri-state enum, not bool
    ("Workspace", "RejectCharacterDeletions"): 0x12,  # tri-state enum, not bool
    # --- opaque blobs (script-unreachable state carried byte-exact) ---
    ("Workspace", "CollisionGroupData"): 0x01,
    # --- engine derives visible state from this at load. Since v2.1.0 the
    # full-capability sweep also reports it dynamically; the static entry
    # remains to pin the expected typeId ---
    ("Lighting", "Technology"): 0x12,  # drives LightingStyle/PrioritizeLightingQuality
}

# Allowlist keys that are script-readable: used purely as decoder canaries
# (extracted value must match the in-session value bit-exactly). Everything
# else is sidecar-only (script-unreachable) state.
ANCHORS = {
    ("Workspace", "Gravity"),
    ("Workspace", "FallenPartsDestroyHeight"),
    ("Workspace", "AirDensity"),
    ("Workspace", "StreamingEnabled"),
    ("Workspace", "ModelStreamingMode"),
    ("Workspace", "Retargeting"),
    ("Workspace", "ClientAnimatorThrottling"),
}


def lz4Decompress(data, outSize):
    out = bytearray()
    i = 0
    while i < len(data) and len(out) < outSize:
        token = data[i]
        i += 1
        litLen = token >> 4
        if litLen == 15:
            while True:
                b = data[i]
                i += 1
                litLen += b
                if b != 255:
                    break
        out += data[i : i + litLen]
        i += litLen
        if i >= len(data):
            break
        offset = struct.unpack_from("<H", data, i)[0]
        i += 2
        matchLen = token & 0xF
        if matchLen == 15:
            while True:
                b = data[i]
                i += 1
                matchLen += b
                if b != 255:
                    break
        matchLen += 4
        start = len(out) - offset
        for j in range(matchLen):
            out.append(out[start + j])
    return bytes(out)


def zstdDecompress(data, outSize):
    """Decompress a zstd-framed chunk body. Prefers the stdlib `compression.zstd`
    (Python 3.14+, no extra dependency); falls back to the `zstandard` package
    on older interpreters. Raises ImportError if neither is available — callers
    treat that as a loud, reported problem rather than silently losing data."""
    try:
        from compression import zstd  # Python 3.14+

        return zstd.decompress(data)
    except ImportError:
        pass
    import zstandard

    return zstandard.ZstdDecompressor().decompress(data, max_output_size=outSize)


def readString(buf, pos):
    n = struct.unpack_from("<I", buf, pos)[0]
    return buf[pos + 4 : pos + 4 + n].decode("utf-8", "replace"), pos + 4 + n


def deinterleave(data, count, width):
    """Roblox stores fixed-width value arrays byte-plane transposed."""
    return [bytes(data[plane * count + i] for plane in range(width)) for i in range(count)]


def interleave(raws, count, width):
    out = bytearray(count * width)
    for i, raw in enumerate(raws):
        for plane in range(width):
            out[plane * count + i] = raw[plane]
    return bytes(out)


def decodeValues(typeId, body, pos, count):
    """Decode `count` primitive values of `typeId` starting at pos. Returns list or None."""
    if typeId == 0x01:  # String: sequential u32-length-prefixed byte blobs
        out = []
        for _ in range(count):
            n = struct.unpack_from("<I", body, pos)[0]
            out.append(body[pos + 4 : pos + 4 + n])
            pos += 4 + n
        return out
    if typeId == 0x02:  # Bool: raw bytes
        return [bool(body[pos + i]) for i in range(count)]
    if typeId == 0x03:  # Int32: interleaved BE, zigzag
        raws = deinterleave(body[pos : pos + 4 * count], count, 4)
        out = []
        for raw in raws:
            v = struct.unpack(">I", raw)[0]
            out.append((v >> 1) ^ -(v & 1))
        return out
    if typeId == 0x04:  # Float32: interleaved BE, sign bit rotated to LSB
        raws = deinterleave(body[pos : pos + 4 * count], count, 4)
        out = []
        for raw in raws:
            v = struct.unpack(">I", raw)[0]
            bits = (v >> 1) | ((v & 1) << 31)
            out.append(struct.unpack(">f", struct.pack(">I", bits))[0])
        return out
    if typeId == 0x05:  # Float64: plain little-endian
        return [struct.unpack_from("<d", body, pos + 8 * i)[0] for i in range(count)]
    if typeId == 0x12:  # Enum: interleaved BE u32
        raws = deinterleave(body[pos : pos + 4 * count], count, 4)
        return [struct.unpack(">I", raw)[0] for raw in raws]
    return None


def encodeValues(typeId, values):
    """Encode a list of primitive values as PROP chunk data. Inverse of decodeValues."""
    if typeId == 0x01:
        return b"".join(struct.pack("<I", len(v)) + v for v in values)
    if typeId == 0x02:
        return bytes(1 if v else 0 for v in values)
    if typeId == 0x03:
        raws = [struct.pack(">I", ((v << 1) ^ (v >> 31)) & 0xFFFFFFFF) for v in values]
        return interleave(raws, len(values), 4)
    if typeId == 0x04:
        raws = []
        for v in values:
            bits = struct.unpack(">I", struct.pack(">f", v))[0]
            raws.append(struct.pack(">I", ((bits << 1) | (bits >> 31)) & 0xFFFFFFFF))
        return interleave(raws, len(values), 4)
    if typeId == 0x05:
        return b"".join(struct.pack("<d", v) for v in values)
    if typeId == 0x12:
        raws = [struct.pack(">I", int(v)) for v in values]
        return interleave(raws, len(values), 4)
    return None


def extract(data, allowlist=None):
    """Extract allowlisted properties from place-file bytes.

    Returns ({(className, propName): {"typeId", "values"}}, [problem strings]).
    """
    if allowlist is None:
        allowlist = ALLOWLIST
    if data[: len(MAGIC)] != MAGIC:
        return {}, ["not a Roblox binary file (magic mismatch)"]

    pos = 32
    classNames = {}
    classCounts = {}
    wantedClasses = {c for c, _ in allowlist}
    results = {}
    problems = []

    while pos + 16 <= len(data):
        chunkName = data[pos : pos + 4]
        comp, uncomp = struct.unpack_from("<II", data, pos + 4)
        bodyStart = pos + 16
        if comp == 0:
            body = data[bodyStart : bodyStart + uncomp]
            pos = bodyStart + uncomp
        else:
            raw = data[bodyStart : bodyStart + comp]
            pos = bodyStart + comp
            if raw[:4] == ZSTD_MAGIC:
                try:
                    body = zstdDecompress(raw, uncomp)
                except ImportError:
                    problems.append(
                        f"zstd chunk encountered ({chunkName!r}) and no zstd decoder available "
                        '(pip install "zstandard", or use Python 3.14+)'
                    )
                    continue
            else:
                body = lz4Decompress(raw, uncomp)

        if chunkName == b"INST":
            classId = struct.unpack_from("<I", body, 0)[0]
            cname, p = readString(body, 4)
            classNames[classId] = cname
            classCounts[classId] = struct.unpack_from("<I", body, p + 1)[0]  # skip u8 objectFormat
        elif chunkName == b"PROP":
            classId = struct.unpack_from("<I", body, 0)[0]
            cname = classNames.get(classId)
            if cname not in wantedClasses:
                continue
            pname, p = readString(body, 4)
            key = (cname, pname)
            if key not in allowlist:
                continue
            typeId = body[p]
            p += 1
            count = classCounts.get(classId, 0)
            expected = allowlist[key]
            if expected is not None and typeId != expected:
                problems.append(
                    f"{cname}.{pname}: type changed! expected 0x{expected:02x} "
                    f"({TYPE_NAMES.get(expected, '?')}), file has 0x{typeId:02x} "
                    f"({TYPE_NAMES.get(typeId, 'unknown')}) — skipping"
                )
                continue
            values = decodeValues(typeId, body, p, count)
            if values is None:
                problems.append(f"{cname}.{pname}: undecodable type 0x{typeId:02x}")
                continue
            results[key] = {"typeId": typeId, "values": values}
        elif chunkName == b"END\x00":
            break

    for key in allowlist:
        if key not in results and not any(key[1] in prob for prob in problems):
            problems.append(f"{key[0]}.{key[1]}: not found in file (renamed, removed, or default-omitted)")

    return results, problems


def _lz4PropClassId(raw):
    """Read the class id only if the LZ4 block starts with four literal bytes."""
    if len(raw) < 5 or raw[:4] == ZSTD_MAGIC or raw[0] >> 4 < 4:
        return None
    pos = 1
    if raw[0] >> 4 == 15:
        # Extended literal length: a run of 255s and one final length byte.
        while pos < len(raw) and raw[pos] == 255:
            pos += 1
        pos += 1
    if pos + 4 <= len(raw):
        return struct.unpack_from("<I", raw, pos)[0]
    return None


# Lune lacks reflection for these service properties. Their wire
# types were verified against a cloud-assembled Studio file.
# Keep them local to avoid changing cloud projection or overriding reflection.
_LOCAL_PROP_FALLBACKS = {
    ("Lighting", "AmbientOcclusionIntensity"): 0x04,
    ("StarterPlayer", "UseImprovedCharacterEvents"): 0x12,
    ("Workspace", "InputSinkEnabled"): 0x12,
    ("Workspace", "ParticlesUseDynamicWind"): 0x12,
}

# Type byte and payload for one instance, verified against Studio's binary
# output. Nonempty content may reference other tables in the original file.
# Never transplant such references into a different binary.
TERRAIN_MAP = ("Terrain", "VoxelGridAssetContentMap")
LOCAL_EMPTY = {
    ("Workspace", "ExplorerIconContent"): b"\x22" + bytes(16),
    TERRAIN_MAP: b"\x23\x02" + bytes(8),
}


def splitEmptyTerrainMap(data):
    """Set aside only a known empty map from a standalone Terrain model.

    Lune cannot deserialize type 0x23. Preserve any other encoding in the
    input so unsupported nonempty maps still produce an integrity warning.
    """
    if not data.startswith(MAGIC) or len(data) < 32 or struct.unpack_from("<II", data, 16) != (1, 1):
        return data, False
    pos = 32
    terrainId = None
    while pos + 16 <= len(data):
        start = pos
        name, comp, size = struct.unpack_from("<4sII", data, start)
        pos += 16 + (comp or size)
        if name not in (b"INST", b"PROP") or size > 128:
            continue
        body = data[start + 16:pos]
        if comp:
            decode = zstdDecompress if body.startswith(ZSTD_MAGIC) else lz4Decompress
            body = decode(body, size)
        classId = struct.unpack_from("<I", body)[0]
        prop, offset = readString(body, 4)
        if name == b"INST" and prop == "Terrain":
            terrainId = classId
        elif (name == b"PROP" and classId == terrainId and prop == TERRAIN_MAP[1]
              and body[offset:] == LOCAL_EMPTY[TERRAIN_MAP]):
            return data[:start] + data[pos:], True
    return data, False


def _localPropType(key, value, localTypes):
    """Lune can omit entire property chunks. Never infer a numeric wire type."""
    if key in ALLOWLIST:
        return ALLOWLIST[key]
    if isinstance(value, bytes):
        return 0x01
    if isinstance(value, bool):
        return 0x02
    reflected = localTypes.get(".".join(key)) or ""
    if not reflected:
        return _LOCAL_PROP_FALLBACKS.get(key)
    if reflected == "Enum" or reflected.startswith("Enum."):
        return 0x12
    return {"Int32": 0x03, "Float32": 0x04, "Float64": 0x05}.get(reflected)


def patchFile(data, patches, *, localTypes=None):
    """Write values back into place-file bytes.

    `patches` is {(className, propName): [values]} (one value per instance of
    the class, in file order). Returns
    (patchedBytes, appliedKeys, problems, omitted). `problems` are fatal —
    something was wrong with a value we could have written. `omitted` are
    properties the engine did not serialize and we could not safely restore.
    Only local builds supply `localTypes` (Class.Property -> reflected type)
    to add missing singleton PROP chunks. Cloud builds only rewrite existing
    chunks. Other chunks are always copied verbatim.
    """
    if data[: len(MAGIC)] != MAGIC:
        return data, set(), ["not a Roblox binary file (magic mismatch)"], []

    out = bytearray(data[:32])
    pos = 32
    classNames = {}
    classCounts = {}
    wantedClasses = {c for c, _ in patches}
    applied = set()
    problems = []
    omitted = []
    insertAt = None

    while pos + 16 <= len(data):
        chunkStart = pos
        chunkName = data[pos : pos + 4]
        comp, uncomp = struct.unpack_from("<II", data, pos + 4)
        bodyStart = pos + 16
        chunkEnd = bodyStart + (uncomp if comp == 0 else comp)
        rawChunk = data[chunkStart:chunkEnd]
        pos = chunkEnd

        def getBody():
            if comp == 0:
                return data[bodyStart : bodyStart + uncomp]
            raw = data[bodyStart : bodyStart + comp]
            if raw[:4] == ZSTD_MAGIC:
                return zstdDecompress(raw, uncomp)  # raises ImportError if no zstd decoder is available
            return lz4Decompress(raw, uncomp)

        replacement = None
        if chunkName == b"INST":
            body = getBody()
            classId = struct.unpack_from("<I", body, 0)[0]
            cname, p = readString(body, 4)
            classNames[classId] = cname
            classCounts[classId] = struct.unpack_from("<I", body, p + 1)[0]
        elif chunkName == b"PROP":
            if localTypes is not None and comp:
                # Large Source and StringValue chunks dominate local builds.
                # Copy unrelated classes straight from Lune without decoding.
                classId = _lz4PropClassId(memoryview(data)[bodyStart:chunkEnd])
                if classId in classNames and classNames[classId] not in wantedClasses:
                    out += rawChunk
                    continue
            body = None
            try:
                body = getBody()
            except Exception as err:
                problems.append(f"PROP chunk skipped (cannot decompress: {err})")
            if body is not None:
                classId = struct.unpack_from("<I", body, 0)[0]
                cname = classNames.get(classId)
                if cname in wantedClasses:
                    pname, p = readString(body, 4)
                    key = (cname, pname)
                    if key in patches:
                        typeId = body[p]
                        count = classCounts.get(classId, 0)
                        expected = ALLOWLIST.get(key)
                        values = patches[key]
                        if expected is not None and typeId != expected:
                            problems.append(
                                f"{cname}.{pname}: type changed! allowlist says 0x{expected:02x}, "
                                f"file has 0x{typeId:02x} ({TYPE_NAMES.get(typeId, 'unknown')}) — NOT patched"
                            )
                        elif len(values) != count:
                            problems.append(
                                f"{cname}.{pname}: value count mismatch (patch has {len(values)}, "
                                f"file has {count} instances) — NOT patched"
                            )
                        else:
                            if localTypes is not None and key in LOCAL_EMPTY and values == [None]:
                                raw = LOCAL_EMPTY[key]
                                encoded = raw[1:] if typeId == raw[0] else None
                            else:
                                encoded = encodeValues(typeId, values)
                            if encoded is None:
                                problems.append(
                                    f"{cname}.{pname}: unencodable type 0x{typeId:02x} — NOT patched"
                                )
                            else:
                                newBody = body[: p + 1] + encoded
                                replacement = chunkName + struct.pack("<III", 0, len(newBody), 0) + newBody
                                applied.add(key)

        if insertAt is None and chunkName in (b"PRNT", b"END\x00"):
            insertAt = len(out)
        out += replacement if replacement is not None else rawChunk
        if chunkName == b"END\x00":
            break

    out += data[pos:]  # never drop trailing bytes

    classIds = {}
    for classId, name in classNames.items():
        # A class split across multiple INST chunks is not a singleton.
        classIds[name] = classId if name not in classIds else None
    additions = bytearray()
    for key, values in patches.items():
        if key in applied or any(f"{key[0]}.{key[1]}" in prob for prob in problems):
            continue
        if key[0] in classIds:
            classId = classIds[key[0]]
            if localTypes is not None and insertAt is not None and classCounts.get(classId) == len(values) == 1:
                raw = LOCAL_EMPTY.get(key) if values == [None] else None
                if raw is None:
                    typeId = _localPropType(key, values[0], localTypes)
                    if typeId is not None:
                        raw = bytes([typeId]) + encodeValues(typeId, values)
                if raw is not None:
                    name = key[1].encode("utf-8")
                    body = struct.pack("<II", classId, len(name)) + name + raw
                    additions += b"PROP" + struct.pack("<III", 0, len(body), 0) + body
                    applied.add(key)
                    continue
            # Absent property with no safe representation. Keep the default.
            omitted.append(
                f"{key[0]}.{key[1]}: not serialized in the applied place "
                f"(engine default) — keeping the engine's value"
            )
        else:
            # The whole class is missing. That is structural, not a default:
            # something the entry files describe did not survive the apply.
            problems.append(
                f"{key[0]}.{key[1]}: class {key[0]} is absent from the file entirely — NOT patched"
            )
    if additions:
        out[insertAt:insertAt] = additions
    return bytes(out), applied, problems, omitted


def renderSidecarValue(typeId, value):
    """Render an extracted value as a [!sidecar] block line value."""
    if typeId == 0x01:
        return 'Base64("' + base64.b64encode(value).decode("ascii") + '")'
    if typeId == 0x02:
        return "true" if value else "false"
    if typeId in (0x03, 0x12):
        return str(int(value))
    return repr(float(value))


def parseSidecarValue(text):
    """Inverse of renderSidecarValue."""
    if text == "true":
        return True
    if text == "false":
        return False
    if text.startswith('Base64("') and text.endswith('")'):
        return base64.b64decode(text[8:-2])
    try:
        return int(text)
    except ValueError:
        return float(text)

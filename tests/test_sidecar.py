import struct

import pytest

from sgfl import sidecar
from tests.helpers import chunk, instChunk, propChunk, place


@pytest.mark.parametrize(
    "typeId,values",
    [
        (0x01, [b"hello", b"", b"world with spaces"]),  # String
        (0x02, [True, False, True]),  # Bool
        (0x03, [0, -1, 1, 2147483647, -2147483648]),  # Int32
        (0x04, [0.0, 1.5, -1.5, 3.1415927]),  # Float32
        (0x05, [0.0, 1.5, -1.5, 1e300]),  # Float64
        (0x12, [0, 1, 4294967295]),  # Enum
    ],
)
def test_encode_decode_values_roundtrip(typeId, values):
    encoded = sidecar.encodeValues(typeId, values)
    decoded = sidecar.decodeValues(typeId, encoded, 0, len(values))
    if typeId == 0x04:
        for a, b in zip(values, decoded):
            assert a == pytest.approx(b, rel=1e-6)
    else:
        assert decoded == values


def test_decode_values_unknown_type_returns_none():
    assert sidecar.decodeValues(0xFF, b"", 0, 0) is None


def test_encode_values_unknown_type_returns_none():
    assert sidecar.encodeValues(0xFF, [1, 2]) is None


@pytest.mark.parametrize(
    "typeId,value",
    [
        (0x01, b"binary\x00blob"),
        (0x02, True),
        (0x02, False),
        (0x03, -7),
        (0x12, 3),
        (0x04, 1.5),
        (0x05, 2.25),
    ],
)
def test_render_parse_sidecar_value_roundtrip(typeId, value):
    rendered = sidecar.renderSidecarValue(typeId, value)
    parsed = sidecar.parseSidecarValue(rendered)
    assert parsed == value


def test_extract_reads_allowlisted_prop():
    data = place(
        instChunk(0, "Workspace", 1),
        propChunk(0, "Gravity", 0x04, [196.2]),
    )
    allowlist = {("Workspace", "Gravity"): 0x04}
    results, problems = sidecar.extract(data, allowlist)
    assert problems == []
    assert results[("Workspace", "Gravity")]["values"][0] == pytest.approx(196.2, rel=1e-5)


def test_extract_ignores_non_allowlisted_prop():
    data = place(
        instChunk(0, "Workspace", 1),
        propChunk(0, "Gravity", 0x04, [196.2]),
        propChunk(0, "Name", 0x01, [b"Workspace"]),
    )
    allowlist = {("Workspace", "Gravity"): 0x04}
    results, problems = sidecar.extract(data, allowlist)
    assert ("Workspace", "Name") not in results
    assert problems == []


def test_extract_flags_missing_allowlisted_prop():
    data = place(instChunk(0, "Workspace", 1))
    allowlist = {("Workspace", "Gravity"): 0x04}
    results, problems = sidecar.extract(data, allowlist)
    assert results == {}
    assert any("not found" in p for p in problems)


def test_extract_flags_type_mismatch():
    data = place(
        instChunk(0, "Workspace", 1),
        propChunk(0, "Gravity", 0x02, [True]),  # allowlist expects Float32
    )
    allowlist = {("Workspace", "Gravity"): 0x04}
    results, problems = sidecar.extract(data, allowlist)
    assert ("Workspace", "Gravity") not in results
    assert any("type changed" in p for p in problems)


def test_extract_none_typeid_accepts_any_decodable_type():
    data = place(
        instChunk(0, "Lighting", 1),
        propChunk(0, "Technology", 0x12, [2]),
    )
    allowlist = {("Lighting", "Technology"): None}
    results, problems = sidecar.extract(data, allowlist)
    assert problems == []
    assert results[("Lighting", "Technology")]["values"] == [2]


def test_extract_rejects_bad_magic():
    results, problems = sidecar.extract(b"not a place file at all")
    assert results == {}
    assert "magic mismatch" in problems[0]


def test_patch_file_round_trips_value():
    data = place(
        instChunk(0, "Workspace", 1),
        propChunk(0, "Gravity", 0x04, [196.2]),
    )
    patched, applied, problems, _ = sidecar.patchFile(data, {("Workspace", "Gravity"): [-99.0]})
    assert problems == []
    assert applied == {("Workspace", "Gravity")}

    results, _ = sidecar.extract(patched, {("Workspace", "Gravity"): 0x04})
    assert results[("Workspace", "Gravity")]["values"][0] == pytest.approx(-99.0, rel=1e-5)


def test_patch_file_preserves_untouched_chunks():
    data = place(
        instChunk(0, "Workspace", 1),
        propChunk(0, "Gravity", 0x04, [196.2]),
        propChunk(0, "Name", 0x01, [b"Workspace"]),
    )
    patched, applied, _, _ = sidecar.patchFile(data, {("Workspace", "Gravity"): [1.0]})
    results, _ = sidecar.extract(patched, {("Workspace", "Gravity"): 0x04, ("Workspace", "Name"): 0x01})
    assert results[("Workspace", "Name")]["values"][0] == b"Workspace"


def test_patch_file_type_mismatch_not_applied():
    data = place(
        instChunk(0, "Workspace", 1),
        propChunk(0, "Gravity", 0x02, [True]),  # file has Bool, ALLOWLIST says Float32
    )
    patched, applied, problems, _ = sidecar.patchFile(data, {("Workspace", "Gravity"): [1.0]})
    assert applied == set()
    assert any("type changed" in p for p in problems)
    assert patched == data


def test_patch_file_count_mismatch_not_applied():
    data = place(
        instChunk(0, "Workspace", 2),
        propChunk(0, "Gravity", 0x04, [196.2, 196.2]),
    )
    patched, applied, problems, _ = sidecar.patchFile(data, {("Workspace", "Gravity"): [1.0]})
    assert applied == set()
    assert any("value count mismatch" in p for p in problems)


def test_an_unserialized_property_is_reported_but_not_fatal():
    """Cloud builds leave engine-omitted properties alone."""
    data = place(instChunk(0, "Workspace", 1))
    _, applied, problems, omitted = sidecar.patchFile(data, {("Workspace", "Gravity"): [1.0]})
    assert applied == set()
    assert problems == []
    assert any("engine default" in o for o in omitted)


def test_local_restores_missing_singleton_props_before_parent_chunk():
    parent = chunk(b"PRNT", b"parenting")
    original = place(
        instChunk(7, "Workspace", 1),
        instChunk(9, "Lighting", 1),
        propChunk(7, "StreamingEnabled", 0x02, [False]),
        parent,
    ) + b"trailing bytes"
    patches = {
        ("Workspace", "StreamingEnabled"): [True],
        ("Workspace", "StreamingTargetRadius"): [256],
        ("Lighting", "Technology"): [3],
        ("Workspace", "AutoSimulate"): [False],
        ("Workspace", "AttributesSerialize"): [b"\0\xff"],
        ("Workspace", "SignalBehavior2"): [2],
        ("Workspace", "CustomCount"): [-27],
        ("Lighting", "CustomFloat"): [1.25],
        ("Workspace", "CustomDouble"): [1.375],
    }
    localTypes = {
        "Workspace.SignalBehavior2": "Enum.SignalBehavior",
        "Workspace.CustomCount": "Int32",
        "Lighting.CustomFloat": "Float32",
        "Workspace.CustomDouble": "Float64",
    }
    patched, applied, problems, omitted = sidecar.patchFile(original, patches, localTypes=localTypes)
    assert problems == omitted == []
    assert applied == set(patches)
    assert patched.endswith(original[original.index(parent) :])
    assert patched.count(b"PROP") == len(patches)
    expected = dict(zip(patches, [0x02, 0x03, 0x12, 0x02, 0x01, 0x12, 0x03, 0x04, 0x05]))
    result, problems = sidecar.extract(patched, expected)
    assert problems == []
    assert {key: prop["values"] for key, prop in result.items()} == patches
    assert sidecar.patchFile(patched, patches, localTypes=localTypes)[0] == patched


def test_local_content_roundtrip_keeps_unknown_terrain_payloads_visible():
    key = sidecar.TERRAIN_MAP
    model = place(instChunk(5, "Terrain", 1))
    model = model[:16] + struct.pack("<II", 1, 1) + model[24:]
    patched, applied, problems, omitted = sidecar.patchFile(model, {key: [None]}, localTypes={})
    assert applied == {key} and not problems and not omitted
    assert sidecar.splitEmptyTerrainMap(patched) == (model, True)
    prefix = key[1].encode()
    nonempty = patched.replace(prefix + sidecar.LOCAL_EMPTY[key], prefix + b"\x23\x02\x01" + bytes(7))
    assert nonempty != patched
    assert sidecar.splitEmptyTerrainMap(nonempty) == (nonempty, False)
    assert sidecar.patchFile(model, {key: [None]})[0] == model


def test_local_only_adds_known_singleton_props():
    data = place(instChunk(0, "Workspace", 1), instChunk(1, "Part", 2))
    patches = {
        ("Workspace", "UnknownNumber"): [1],
        ("Workspace", "UnsupportedType"): [3.0],
        ("Part", "Anchored"): [True, True],
        ("Part", "Mismatch"): [False],
        ("Workspace", "StreamingEnabled"): [True],
    }
    patched, applied, problems, omitted = sidecar.patchFile(
        data, patches, localTypes={"Workspace.UnsupportedType": "Int64"}
    )
    assert not problems
    assert applied == {("Workspace", "StreamingEnabled")}
    assert len(omitted) == 4
    assert patched == place(
        instChunk(0, "Workspace", 1),
        instChunk(1, "Part", 2),
        propChunk(0, "StreamingEnabled", 0x02, [True]),
    )


def test_local_fallbacks_only_fill_reflection_gaps():
    data = place(instChunk(1, "Lighting", 1), instChunk(2, "StarterPlayer", 1), instChunk(3, "Workspace", 1))
    patches = {
        ("Lighting", "AmbientOcclusionIntensity"): [1],
        ("StarterPlayer", "UseImprovedCharacterEvents"): [0],
        ("Workspace", "InputSinkEnabled"): [0],
        ("Workspace", "ParticlesUseDynamicWind"): [0],
    }
    patched, applied, problems, omitted = sidecar.patchFile(data, patches, localTypes={})
    assert not problems and not omitted
    assert applied == set(patches)
    expected = dict(zip(patches, [0x04, 0x12, 0x12, 0x12]))
    assert sidecar.extract(patched, expected)[1] == []

    reflected = {"Workspace.InputSinkEnabled": "Int32", "Workspace.ParticlesUseDynamicWind": "Int64"}
    patched, _, problems, omitted = sidecar.patchFile(data, patches, localTypes=reflected)
    assert not problems and len(omitted) == 1
    assert propChunk(3, "InputSinkEnabled", 0x03, [0]) in patched
    assert b"ParticlesUseDynamicWind" not in patched
    assert sidecar.patchFile(data, patches)[0] == data


def test_local_does_not_insert_over_type_error_or_missing_class():
    data = place(instChunk(2, "Workspace", 1), propChunk(2, "Gravity", 0x02, [True]))
    patches = {("Workspace", "Gravity"): [1.0], ("Lighting", "Technology"): [3]}
    patched, applied, problems, omitted = sidecar.patchFile(data, patches, localTypes={})
    assert not applied and not omitted
    assert patched == data
    assert any("type changed" in p for p in problems)
    assert any("absent from the file entirely" in p for p in problems)


def test_local_does_not_add_a_prop_to_ambiguous_classes():
    data = place(instChunk(0, "Part", 1), instChunk(1, "Part", 1))
    patched, applied, problems, omitted = sidecar.patchFile(data, {("Part", "Anchored"): [True]}, localTypes={})
    assert patched == data and not applied and not problems
    assert len(omitted) == 1


def test_local_lz4_fast_path_requires_a_literal_class_id():
    assert sidecar._lz4PropClassId(sidecar.ZSTD_MAGIC + b"1234") is None
    assert sidecar._lz4PropClassId(b"\x10\x00\x01\x00\x50abcde") is None
    assert sidecar._lz4PropClassId(b"\xf0\xff\xff\xff\xff") is None
    assert sidecar._lz4PropClassId(b"\x40\x01\x02\x03\x04") == 0x04030201


def test_local_skips_only_unrelated_lz4_props(monkeypatch):
    def compressed(prop):
        body = prop[16:]
        size = len(body)
        extension = b""
        if size >= 15:
            groups, remainder = divmod(size - 15, 255)
            extension = b"\xff" * groups + bytes([remainder])
        raw = bytes([min(size, 15) << 4]) + extension + body
        return b"PROP" + struct.pack("<III", len(raw), size, 0) + raw

    unrelated = compressed(propChunk(1, "Source", 0x01, [b"abc" * 500]))
    original = place(
        instChunk(1, "ModuleScript", 1),
        instChunk(0, "Workspace", 1),
        unrelated,
        compressed(propChunk(0, "Gravity", 0x04, [1.5])),
    )
    sizes = []
    decompress = sidecar.lz4Decompress

    def track(data, size):
        sizes.append(size)
        return decompress(data, size)

    monkeypatch.setattr(sidecar, "lz4Decompress", track)
    patches = {("Workspace", "Gravity"): [5.0]}
    patched, applied, problems, omitted = sidecar.patchFile(original, patches, localTypes={})
    assert applied == set(patches) and not problems and not omitted
    assert len(sizes) == 1 and sizes[0] < 100
    assert unrelated in patched and propChunk(0, "Gravity", 0x04, [5.0]) in patched
    sizes.clear()
    assert sidecar.patchFile(original, patches)[0] == patched
    assert len(sizes) == 2


def test_a_missing_class_is_still_fatal():
    """Nothing of the class is in the file at all. That is structural — what
    the entry files describe did not survive the apply — not a default."""
    data = place(instChunk(0, "Lighting", 1))
    _, applied, problems, omitted = sidecar.patchFile(data, {("Workspace", "Gravity"): [1.0]})
    assert applied == set()
    assert omitted == []
    assert any("absent from the file entirely" in p for p in problems)


def test_patch_file_rejects_bad_magic():
    patched, applied, problems, _ = sidecar.patchFile(b"nope", {("Workspace", "Gravity"): [1.0]})
    assert patched == b"nope"
    assert applied == set()
    assert "magic mismatch" in problems[0]


def test_lz4_decompress_literal_only_block():
    # token 0x30 = litLen 3, matchLen 0 (never used since output already at outSize)
    literal = b"abc"
    token = bytes([len(literal) << 4])
    block = token + literal
    assert sidecar.lz4Decompress(block, len(literal)) == literal


def test_zstd_decompress_roundtrip_via_fallback_package():
    zstandard = pytest.importorskip("zstandard")
    payload = b"hello zstd world" * 10
    frame = zstandard.ZstdCompressor().compress(payload)
    assert sidecar.zstdDecompress(frame, len(payload)) == payload


def test_deinterleave_interleave_roundtrip():
    raws = [b"\x01\x02\x03\x04", b"\x05\x06\x07\x08", b"\x09\x0a\x0b\x0c"]
    interleaved = sidecar.interleave(raws, len(raws), 4)
    assert sidecar.deinterleave(interleaved, len(raws), 4) == raws

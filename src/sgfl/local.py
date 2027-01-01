"""Local development builds. Never resolve an environment or contact Open Cloud."""

import hashlib
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from . import checkout, cloud, discovery, lune, operations, sidecar
from .util import SGFLError, announceStep, resetIntegrityWarnings, runCommand, warn

DRIVER = Path(__file__).parent / "lua" / "local.luau"


def stateDir() -> Path:
    return Path(os.environ.get("SGFL_LOCAL_DIR", "~/.sgfl/local")).expanduser().resolve()


def readConfig(path: Optional[Path]) -> dict:
    if path is None:
        path = Path("sgfl.local.json")
        if not path.exists():
            return {}
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise SGFLError(f"Cannot read {path}.", details=str(err)) from err
    if not isinstance(config, dict) or set(config) - {"mounts", "test", "profiles", "description"}:
        raise SGFLError(f"{path} has invalid local project fields.")
    if not isinstance(config.get("description", ""), str):
        raise SGFLError(f"{path}: 'description' must be text.")
    if "test" in config and not isinstance(config["test"], str):
        raise SGFLError(f"{path}: 'test' must be a Luau script path.")
    profiles = config.get("profiles", {})
    if not isinstance(profiles, dict):
        raise SGFLError(f"{path}: 'profiles' must be an object.")
    for name, profile in profiles.items():
        discovery.validateProfile(name, profile)
    mounts = config.get("mounts", [])
    if not isinstance(mounts, list):
        raise SGFLError(f"{path}: 'mounts' must be a list.")
    for item in mounts:
        if (not isinstance(item, dict) or set(item) != {"parent", "file"}
                or not all(isinstance(v, str) and v.strip() for v in item.values())
                or not all(item["parent"].split("."))
                or Path(item["file"]).suffix.lower() not in (".rbxm", ".rbxmx")):
            raise SGFLError(f"{path}: each mount needs a 'parent' path and a model 'file'.")
    return config


def atomicWrite(path: Path, data: bytes, *, expected=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp as stream:
            stream.write(data)
        if expected is not None and checkout.fingerprint(path) != expected:
            raise SGFLError(f"{path} changed during the operation. Leaving the current file untouched.")
        if path.suffix.lower() == ".rbxl" and Path(str(path) + ".lock").exists():
            raise SGFLError(f"Studio has locked {path}. Choose another output.")
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


@contextmanager
def _projectCache():
    # One last-good artifact per checkout. The OS releases the lock on a crash.
    key = hashlib.sha256(os.fsencode(Path.cwd())).hexdigest()
    cache = stateDir() / "cache" / key
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (cache / "lock").open("a+") as lock:
        if not operations._lockFile(lock):
            raise SGFLError(f"Timed out waiting for the local build lock at {cache}.")
        try:
            yield cache
        finally:
            operations._unlockFile(lock)


def _sourceKey() -> Optional[bytes]:
    """Skip both tools only for a pinned project with ordinary file mounts.

    Hash a superset of Rojo inputs, including nested projects, new files,
    empty directories and metadata. For other layouts use the Rojo output.
    """
    if Path("wally.toml").exists() or not Path("rokit.toml").is_file():
        return None
    pins = Path("rokit.toml").read_bytes()
    digest = hashlib.sha256(pins)
    rojo = shutil.which("rojo")
    if not rojo or not re.search(rb'(?m)^\s*rojo\s*=\s*"[^"]+@\d+\.\d+\.\d+"', pins):
        return None
    stat = os.stat(rojo)
    digest.update(str((rojo, stat.st_size, stat.st_mtime_ns)).encode())

    seen = set()

    def visit(path):
        if path in seen:
            return
        seen.add(path)
        if path.is_absolute() or ".." in path.parts or path == Path(".") or path.is_symlink():
            raise ValueError("non-local mount")
        digest.update(os.fsencode(path) + b"\0")
        if path.is_dir():
            digest.update(b"D")
            for child in sorted(path.iterdir()):
                visit(child)
            return
        if not path.is_file():
            raise ValueError("unavailable input")
        data = path.read_bytes()
        digest.update(b"F" + hashlib.sha256(data).digest())
        if path.name.endswith((".project.json", ".project.jsonc")):
            project = json.loads(data)
            if not isinstance(project, dict) or "tree" not in project:
                raise ValueError("unknown project format")
            visitTree(project["tree"], path.parent)

    def visitTree(node, parent):
        if not isinstance(node, dict):
            return
        if "$path" in node:
            if not isinstance(node["$path"], str):
                raise ValueError("optional mount")
            mount = parent / node["$path"]
            visit(mount)
            for meta in sorted(mount.parent.glob("*.meta.json*")):
                visit(meta)
        for name, child in node.items():
            if not name.startswith("$"):
                visitTree(child, parent)

    try:
        visit(Path("default.project.json"))
    except (OSError, ValueError):
        return None
    return digest.digest()


def _cacheHit(cache: Path, key: str):
    try:
        info = json.loads((cache / "build.json").read_bytes())
        if (info["key"] == key and isinstance(info["entries"], int)
                and isinstance(info["patched"], int) and isinstance(info["warnings"], list)):
            data = (cache / "place.rbxl").read_bytes()
            if data.startswith(sidecar.MAGIC) and operations._artifactDigest(data) == info["sha256"]:
                return data, info
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _apply(work: Path, script: str, container: bytes, patches: dict, mounts: list):
    (work / "input.bin").write_bytes(container)
    (work / "apply.luau").write_text(script, encoding="utf-8")
    (work / "properties.json").write_text(json.dumps(list(patches)), encoding="utf-8")
    models = []
    for index, (parent, data) in enumerate(mounts):
        model = work / f"mount-{index}.rbxm"
        model.write_bytes(data)
        models.append({"parent": parent, "file": str(model)})
    (work / "mounts.json").write_text(json.dumps(models), encoding="utf-8")
    result = runCommand([lune.executable(stateDir()), "run", str(DRIVER), str(work)],
                        step=f"Applying SGFL entries with verified Lune {lune.VERSION}.")
    report = json.loads((work / "result.json").read_bytes())
    warnings = list(report["warnings"])
    if result.stderr.strip():
        warnings.append(result.stderr.strip())
    if report["failedRefs"]:
        raise SGFLError("Unresolved instance references in local build.", details="\n".join(warnings))
    if not report["appliedEntries"]:
        raise SGFLError("No SGFL entry roots were applied. Check assets.json and the saved files.")
    for item in report["patchProps"]:
        value = item.get("value")  # nil represents a verified empty Content property
        if isinstance(value, str):
            value = value.encode("utf-8")
        patches[item["className"], item["prop"]] = [value]
    if not report.get("replacedTerrain"):
        patches.pop(sidecar.TERRAIN_MAP, None)

    data = (work / "result.rbxl").read_bytes()
    data, applied, problems, omitted = sidecar.patchFile(data, patches, localTypes=report["types"])
    if problems:
        raise SGFLError("Local sidecar patch failed.", details="\n".join(problems))
    if omitted:
        props = ", ".join(item.partition(":")[0] for item in omitted)
        warnings.append(f"Lune omitted {len(omitted)} properties. Studio will use defaults for {props}.")
    return data, {"entries": report["appliedEntries"], "patched": len(applied), "warnings": warnings}


def _assemble(work: Path, cache: Path, config: dict, noCache: bool):
    table = operations._loadAssetTable()
    operations._checkForLegacyAssets(table)
    entries = cloud.collectEntryFiles(table)
    if not entries:
        raise SGFLError("No .sgfl entry files found for the local build.")
    hook = Path("postapply.luau")
    source = hook.read_text(encoding="utf-8") if hook.is_file() else None
    script = cloud.loadCloudScript("apply.luau", cloud.buildProjectionConfig(table), source)
    patches = cloud.parseSidecarBlocks(table, dict(entries))
    for spec in table.values():
        if spec["robloxPath"] != "Workspace" or spec["mode"] != "children":
            continue
        for index, (name, data) in enumerate(entries):
            if name == f"{spec['folder']}/Terrain.sgfl.rbxm":
                model, preserved = sidecar.splitEmptyTerrainMap(data)
                if preserved:
                    entries[index] = (name, model)
                    patches[sidecar.TERRAIN_MAP] = [None]
    container = cloud.packContainer(entries)
    mounts = [(item["parent"], Path(item["file"]).read_bytes()) for item in config.get("mounts", [])]
    base = work / "base.rbxl"
    sourceKey = _sourceKey()
    inputs = [container, bytes([sidecar.TERRAIN_MAP in patches]), script.encode(), DRIVER.read_bytes(), Path(sidecar.__file__).read_bytes(),
              Path(__file__).read_bytes(), lune.VERSION.encode(), Path(lune.__file__).read_bytes()]
    if sourceKey is None:
        operations._runRojoBuild(str(base))
        inputs.append(base.read_bytes())
    else:
        inputs.append(sourceKey)
    for parent, data in mounts:
        inputs.extend((parent.encode(), data))
    key = hashlib.sha256(b"".join(hashlib.sha256(part).digest() for part in inputs)).hexdigest()
    if not noCache:
        hit = _cacheHit(cache, key)
        if hit:
            return hit[0], hit[1], True

    if sourceKey is not None:
        operations._runRojoBuild(str(base))
        if _sourceKey() != sourceKey:
            raise SGFLError("Rojo inputs changed during compilation. Retry the local build.")
    data, info = _apply(work, script, container, patches, mounts)
    info.update(key=key, sha256=operations._artifactDigest(data))
    atomicWrite(cache / "place.rbxl", data)
    atomicWrite(cache / "build.json", json.dumps(info).encode())
    return data, info, False


def buildLocal(out: Path, config: dict, *, noCache: bool = False, failOnWarn: bool = False) -> dict:
    resetIntegrityWarnings()
    if out.suffix.lower() != ".rbxl" or out.resolve() == Path("Place.rbxl").resolve():
        raise SGFLError("Choose a .rbxl output other than SGFL's shared Place.rbxl.")
    if Path(str(out) + ".lock").exists():
        raise SGFLError(f"Studio has locked {out}. Close the file or choose another output.")
    with _projectCache() as cache, tempfile.TemporaryDirectory(dir=cache) as scratch:
        previous = checkout.fingerprint(out)
        data, info, hit = _assemble(Path(scratch), cache, config, noCache)
        for message in info["warnings"]:
            warn(message, integrity=True)
        operations._enforceIntegrity(failOnWarn)
        atomicWrite(out, data, expected=previous)
    status = "cache hit" if hit else "assembled"
    announceStep(f"Local build {status}, {info['entries']} entries, {info['patched']} sidecar properties, "
                 f"sha256 {info['sha256'][:16]}. Wrote {out}.")
    return {**info, "cached": hit, "path": str(out)}

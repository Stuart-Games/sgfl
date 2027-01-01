"""Read-only checkout inspection for CLI and MCP. Never fetch or reconnect."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from .util import SGFLError


def _read(command, cwd=None):
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return None
    return os.fsdecode(result.stdout) if result.returncode == 0 else None


def _git(root, *args):
    return _read(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", *args], root)


def revision(root=None):
    return (_git(root, "rev-parse", "--verify", "HEAD") or "unknown").strip()


def _status(raw):
    headers, changes = {}, {}
    groups = {"staged": [], "unstaged": [], "untracked": [], "conflicts": []}
    for record in raw.split("\0"):
        if record.startswith("# branch."):
            name, _, value = record[9:].partition(" ")
            headers[name] = value
        elif record.startswith("? "):
            changes[record[2:]] = "??"
            groups["untracked"].append(record[2:])
        elif record.startswith(("1 ", "u ")):
            # --no-renames leaves just ordinary and unmerged records. Split
            # only the fixed-width metadata so spaces/newlines survive.
            merged = record.startswith("u ")
            fields = record.split(" ", 10 if merged else 8)
            path, status = fields[-1], fields[1]
            changes[path] = status.replace(".", " ")
            if merged:
                groups["conflicts"].append(path)
                continue
            if status[0] != ".":
                groups["staged"].append(path)
            if status[1] != ".":
                groups["unstaged"].append(path)
    ab = re.fullmatch(r"\+(\d+) -(\d+)", headers.get("ab", ""))
    return {
        "branch": headers.get("head"), "revision": headers.get("oid", "unknown"),
        "upstream": headers.get("upstream"), "hasUpstream": "upstream" in headers,
        "ahead": int(ab[1]) if ab else None, "behind": int(ab[2]) if ab else None,
        "changes": changes, "dirty": len(changes), **groups,
    }


def gitInfo(root):
    raw = _git(root, "status", "--porcelain=v2", "--branch", "--no-renames", "-z", "--untracked-files=all")
    if raw is None:
        return {"branch": None, "revision": "unknown", "changes": None}
    result = _status(raw)
    head = result["revision"]
    if re.fullmatch("[0-9a-f]{40,64}", head):
        commit = _git(root, "log", "-1", "--format=%ct%x00%s", head)
        if commit:
            timestamp, _, subject = commit.rstrip("\n").partition("\0")
            result.update(commitTime=int(timestamp), subject=subject)
    # A fetch of any ref updates FETCH_HEAD. It is evidence of local fetch
    # activity only, never a guarantee that the upstream still matches.
    fetched = _git(root, "rev-parse", "--git-path", "FETCH_HEAD")
    try:
        result["fetchHeadTime"] = (root / fetched.rstrip("\n")).stat().st_mtime if fetched else None
    except OSError:
        result["fetchHeadTime"] = None
    result["checkedAt"] = int(time.time())
    result["upstreamSource"] = "local tracking ref"
    return result


def _origin(root):
    # Match HTTPS and SSH clone forms locally. Remote URLs may contain credentials.
    value = (_git(root, "config", "--local", "--get", "remote.origin.url") or "").strip()
    value = re.sub(r"^(?:\w+://)?(?:[^/@]+@)?([^/:]+)[:/]", r"\1/", value)
    return value.rstrip("/").removesuffix(".git")


def peers(root, listeners):
    origin = _origin(root)
    if not origin:
        return []
    candidates = {Path(s["cwd"]) for s in listeners if s.get("cwd")}
    try:
        candidates.update(p for p in root.parent.iterdir()
                          if not p.is_symlink() and (p / ".git").exists() and (p / "assets.json").is_file())
    except OSError:
        pass
    others = []
    for other in sorted(candidates):
        if other == root or _origin(other) != origin:
            continue
        others.append({"root": str(other), "branch": (_git(other, "branch", "--show-current") or "").strip(),
                       "revision": revision(other), "ports": [s["port"] for s in listeners if s.get("cwd") == str(other)]})
    return others


def _sockets(raw):
    pid, command = None, ""
    for line in (raw or "").splitlines():
        if line.startswith("p"):
            pid, command = line[1:], ""
        elif line.startswith("c"):
            command = line[1:]
        elif line.startswith("n") and pid and pid.isdigit():
            yield int(pid), command, line[1:]


def listeners():
    # Never bind or send requests to the configured port. Pair both ends
    # of an established socket with the actual listener's process ID.
    tool = shutil.which("lsof")
    if not tool:
        return []
    entries = []
    raw = _read([tool, "-nP", "-a", "-c", "rojo", "-iTCP", "-sTCP:LISTEN", "-Fpcn"])
    for pid, command, address in _sockets(raw):
        port = address.rpartition(":")[2]
        if command != "rojo" or not port.isdigit():
            continue
        cwd = _read([tool, "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
        folder = next((s[1:] for s in (cwd or "").splitlines() if s.startswith("n")), None)
        connections = list(_sockets(_read([tool, "-nP", "-iTCP:" + port, "-sTCP:ESTABLISHED", "-Fpcn"])))
        reverse = {"->".join(addr.split("->")[::-1]) for p, _, addr in connections if p == pid and "->" in addr}
        studio = sorted({p for p, name, addr in connections
                         if name in ("RobloxStudio", "RobloxStudioBeta") and addr in reverse})
        entries.append({"pid": pid, "port": int(port), "address": address, "cwd": folder,
                        "listening": True, "studioPids": studio, "studioConnected": True if studio else None,
                        "syncVerified": None})
    return entries


def rojo(root, observed):
    try:
        project = json.loads((root / "default.project.json").read_bytes())
    except (OSError, ValueError):
        project = {}
    if not isinstance(project, dict):
        project = {}
    port = project.get("servePort", 34872)
    entries = [dict(s, sameCheckout=Path(s["cwd"]).resolve() == root if s["cwd"] else None) for s in observed]
    same = [s for s in entries if s["sameCheckout"]]
    occupied = [s for s in entries if s["port"] == port and s["sameCheckout"] is False]
    status = "same-checkout" if same else "different-checkout" if occupied else "unknown"
    return {"configuredPort": port, "servePlaceIds": project.get("servePlaceIds"), "listeners": entries,
            "checkoutEvidence": "Rojo process working directory",
            "status": status, "portConflict": bool(occupied), "multipleServers": len(same) > 1}


def fingerprint(path):
    """Detect replacements, edits, new files and deletions without taking a lock."""
    if path.is_symlink():
        raise SGFLError(f"Refusing to follow a symlink at {path}.")
    try:
        if not path.exists():
            return "missing"
        if not path.is_file():
            raise SGFLError(f"Expected a regular file at {path}.")
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError as err:
        raise SGFLError(f"Cannot recheck {path}.", details=str(err)) from err


def context(files=(), expect=None):
    from . import activity

    root = Path.cwd().resolve()
    report = gitInfo(root)
    observed = listeners()
    report.update(root=str(root), rojo=rojo(root, observed), otherCheckouts=peers(root, observed))
    claims = activity.active(root)
    report["claims"] = claims
    report["claimConflicts"] = [name for name, labels in claims.items() if len(labels) > 1]
    if expect is not None and not files:
        raise SGFLError("--expect requires the same --file arguments used for the original snapshot.")
    if files:
        hashes = {}
        for name in files:
            path = activity.relative(root, name)
            hashes[path.as_posix()] = fingerprint(root / path)
        digest = hashlib.sha256()
        for value in (str(root), report["branch"], report["revision"], *sorted(hashes.items())):
            digest.update(os.fsencode(str(value)) + b"\0")
        token = digest.hexdigest()
        if expect is not None and token != expect:
            raise SGFLError("Selected files or checkout changed. Re-read and reconcile before writing.")
        changes = report["changes"]
        report.update(snapshot=token, files=sorted(hashes),
                      overlaps=sorted(set(hashes) & changes.keys()) if changes is not None else None,
                      claimedFiles={k: claims[k] for k in hashes if k in claims})
    return report

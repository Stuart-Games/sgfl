"""Short-lived edit intentions, never locks or assertions of authorship."""

import getpass
import hashlib
import json
import os
from pathlib import Path
import time

from .util import SGFLError


def creator():
    """An agent's stable context is separate from its display label."""
    for key in ("SGFL_AGENT_ID", "CODEX_THREAD_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_SESSION_ID", "TERM_SESSION_ID"):
        if os.environ.get(key):
            identity = f"{key}:{os.environ[key]}"
            break
    else:
        identity = f"parent:{os.getppid()}"
    return hashlib.sha256(identity.encode()).hexdigest()


def label(owner=None):
    return owner or os.environ.get("SGFL_OWNER") or f"{getpass.getuser()}-{creator()[:6]}"


def relative(root, name):
    path = Path(name)
    if (path.is_absolute() or ".." in path.parts or ".git" in path.parts or path == Path(".")
            or not (root / path).resolve().is_relative_to(root)):
        raise SGFLError("Use a checkout-relative file path.")
    return path


def _directory(root):
    from .local import stateDir

    return stateDir() / "activity" / hashlib.sha256(os.fsencode(root)).hexdigest()


def active(root):
    claims = {}
    for path in sorted(_directory(root).glob("*.json")):
        try:
            record = json.loads(path.read_bytes())
            if record["until"] <= time.time() or not isinstance(record["owner"], str):
                continue
            for name in record["files"]:
                claims.setdefault(name, []).append({"owner": record["owner"], "until": record["until"]})
        except (OSError, TypeError, ValueError, KeyError):
            continue
    return claims


def claim(files=(), owner=None, done=False):
    from .local import atomicWrite

    root = Path.cwd()
    path = _directory(root) / (creator() + ".json")
    if done:
        if files:
            raise SGFLError("Use --done alone to clear your current claim.")
        path.unlink(missing_ok=True)
        return {"cleared": True}
    if not files:
        raise SGFLError("Supply the paths you plan to edit or use --done.")
    names = sorted({relative(root, name).as_posix() for name in files})
    record = {"owner": label(owner), "files": names, "until": int(time.time()) + 3600}
    atomicWrite(path, json.dumps(record).encode())
    current = active(root)
    return {**record, "overlaps": [name for name in names if len(current.get(name, [])) > 1]}

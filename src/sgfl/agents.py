"""Project-scoped setup. Never install servers during discovery or a build."""

import json
from pathlib import Path
import re
import shutil
import stat

from . import checkout, discovery, local
from .util import RULES_GITIGNORE_LINE, SGFLError, announceStep, syncClaudeConventions

_START = "<!-- sgfl:begin -->"
_END = "<!-- sgfl:end -->"
_GUIDE = f"""{_START}
## Local Roblox development

With SGFL 2.16 or later, run `sgfl inspect --json` in the game root or use
the SGFL MCP tool `inspect_project`. The inventory lists this checkout's
tests, targets, aliases and runnable commands. Choose the requested target
and verify the result. A startup check alone does not verify gameplay.

Share the active checkout and existing Rojo server. Check the branch, Rojo
directory and changed files. For edits, declare your paths with
`sgfl claim --owner NAME PATH...` and clear with `sgfl claim --done`.
Use `sgfl inspect --file PATH --json` (repeat --file as needed), review
overlaps and preserve other edits, including unclaimed ones. Repeat with
`--expect SNAPSHOT` from `checkout.snapshot` just before writing. If the
check fails, re-read and reconcile.
Apply small contextual edits. Do not change shared Git state or publish
without explicit approval. Build disposable snapshots from disk. Stop only
your own test sessions and leave the developer's Studio alone. Run one
combined test and review at handoff.
{_END}"""


def _contents(path):
    if path.is_symlink():
        raise SGFLError(f"Refusing to edit a symlink at {path}.")
    return path.read_bytes().decode("utf-8") if path.exists() else ""


def syncGuide():
    path = Path("AGENTS.md")
    before = checkout.fingerprint(path)
    original = _contents(path)
    if re.search(r"^<{7} ", original, re.MULTILINE):
        raise SGFLError("AGENTS.md contains merge conflict markers. File left unchanged.")
    newline = "\r\n" if "\r\n" in original else "\n"
    block = _GUIDE.replace("\n", newline)
    if _START in original or _END in original:
        if (original.count(_START) != 1 or original.count(_END) != 1
                or original.index(_START) > original.index(_END)):
            raise SGFLError("Ambiguous SGFL markers in AGENTS.md. File left unchanged.")
        updated = original[:original.index(_START)] + block + original[original.index(_END) + len(_END):]
    else:
        separator = newline if original.endswith(newline) else newline * 2
        updated = original + (separator if original else "") + block + newline
    if updated == original:
        return False
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    local.atomicWrite(path, updated.encode("utf-8"), expected=before)
    if mode is not None:
        path.chmod(mode)
    return True


def syncProjectGuides():
    """Refresh agent instructions without changing MCP settings or CLAUDE.md."""
    if syncClaudeConventions():
        announceStep(f"Updated Claude Code instructions in {RULES_GITIGNORE_LINE}.")
    existed = Path("AGENTS.md").exists()
    if not syncGuide():
        return False
    announceStep("Updated the SGFL section in AGENTS.md." if existed
                 else "Created AGENTS.md with SGFL development instructions.")
    return True


def registerCodex():
    """Explicit, project-only opt-in. Avoid rewriting unrelated TOML."""
    path = Path(".codex/config.toml")
    if path.parent.is_symlink():
        raise SGFLError("Refusing to edit a linked .codex directory.")
    before = checkout.fingerprint(path)
    original = _contents(path)
    exe = discovery.command()
    resolved = shutil.which(exe)
    if not resolved or Path(resolved).resolve().is_relative_to(Path.cwd()):
        raise SGFLError("Install SGFL outside this game checkout before registering it.")
    root = str(Path.cwd())
    block = "\n".join([
        "[mcp_servers.sgfl]",
        f"command = {json.dumps(str(Path(resolved).absolute()), ensure_ascii=False)}",
        f"args = {json.dumps(['mcp', '--project', root], ensure_ascii=False)}",
        f"cwd = {json.dumps(root, ensure_ascii=False)}",
        "tool_timeout_sec = 480",
        "",
    ])
    if block in original:
        return False
    if re.search(r"(?m)^\s*(?:\[\s*)?mcp_servers\s*(?:\.\s*sgfl\b|=)", original.replace('"', '').replace("'", "")):
        raise SGFLError("A Codex SGFL server or inline MCP table already exists. Config left unchanged.")
    updated = original + ("\n\n" if original else "") + block
    try:
        import tomllib
    except ImportError:
        if original:
            raise SGFLError("Python 3.11+ is required to validate an existing Codex config.")
    else:
        try:
            tomllib.loads(updated)
        except ValueError as err:
            raise SGFLError("Cannot safely extend the existing Codex config.", details=str(err)) from err
    local.atomicWrite(path, updated.encode("utf-8"), expected=before)
    return True

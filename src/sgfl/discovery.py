"""Shared project inventory and scenario selection for CLI and MCP clients."""

import json
from pathlib import Path
import re
import shutil
import sys

from . import checkout, lune, operations
from .util import SGFLError


def command():
    # Preserve pipx suffixes when multiple SGFL versions are installed.
    name = Path(sys.argv[0]).name.removesuffix(".exe")
    return name if re.fullmatch(r"sgfl@[A-Za-z0-9_.-]+", name) else "sgfl"


def projectFile(name):
    path = Path(name)
    if path.is_absolute() or not path.resolve().is_relative_to(Path.cwd()):
        raise SGFLError(f"Expected a path within the game checkout, got {name!r}.")
    return path


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value)


def validateProfile(name, item):
    keys = {"prepare", "clientTest", "serverTest", "description", "targets", "aliases", "defaultTarget", "editableAssets"}
    if not _identifier(name) or not isinstance(item, dict) or set(item) - keys:
        raise SGFLError(f"Invalid profile {name!r}. Check the profile name and fields.")
    scripts = set(item) & {"prepare", "clientTest", "serverTest"}
    if not scripts or {"clientTest", "serverTest"} <= scripts:
        raise SGFLError(f"Profile {name} needs an Edit preparation or a single client or server test.")
    for key in scripts:
        if not isinstance(item[key], str) or not item[key].endswith(".luau"):
            raise SGFLError(f"Profile {name} needs a .luau path for {key}.")
        projectFile(item[key])
    if not isinstance(item.get("description", ""), str) or not isinstance(item.get("editableAssets", False), bool):
        raise SGFLError(f"Invalid description or editableAssets flag in {name}.")
    if item.get("editableAssets") and "prepare" not in scripts:
        raise SGFLError(f"Profile {name} needs an Edit preparation to use editableAssets.")
    targets(item)


def targets(item):
    """Read named cases or discover matching child directories without running game code."""
    values = item.get("targets", [])
    if isinstance(values, dict):
        if (set(values) != {"directory", "requires"} or
                not all(isinstance(v, str) and v for v in values.values())):
            raise SGFLError("Target discovery needs a directory and a required relative file.")
        folder = projectFile(values["directory"])
        required = Path(values["requires"])
        if required.is_absolute() or ".." in required.parts or not folder.is_dir():
            raise SGFLError(f"Invalid target directory or required file in {folder}.")
        values = sorted(p.name for p in folder.iterdir()
                        if not p.is_symlink() and p.is_dir() and (p / required).is_file())
    if not isinstance(values, list) or not all(_identifier(t) for t in values):
        raise SGFLError("Targets must be simple IDs or a directory discovery rule.")
    if "targets" in item and not values:
        raise SGFLError("No targets found. Check the profile and project checkout.")
    aliases = item.get("aliases", {})
    if not isinstance(aliases, dict) or any(not _identifier(k) or v not in values for k, v in aliases.items()):
        raise SGFLError("Each alias must refer to a discovered target.")
    names = list(values) + list(aliases)
    if len({x.casefold() for x in names}) != len(names):
        raise SGFLError("Ambiguous target or alias. Names must be unique ignoring case.")
    if "defaultTarget" in item and item["defaultTarget"] not in values:
        raise SGFLError("The default target is not available in this checkout.")
    return values


def select(config, profile=None, target=None, *, allTargets=False, cloud=None):
    if profile is None:
        if target is not None or allTargets:
            raise SGFLError("Choose --profile before selecting a target. See sgfl inspect --json.")
        return [None]
    if cloud:
        raise SGFLError("--profile requires a local source build.")
    if profile not in config.get("profiles", {}):
        raise SGFLError(f"Unknown Studio profile {profile}. Check sgfl.local.json.")
    item = config["profiles"][profile]
    choices = targets(item)
    if allTargets:
        if target is not None or not choices:
            raise SGFLError("--all requires a profile with targets and no --target.")
        return choices
    if not choices and target is None:
        return [None]
    if target is None:
        target = item.get("defaultTarget")
    lookup = {v.casefold(): v for v in choices}
    lookup.update({k.casefold(): v for k, v in item.get("aliases", {}).items()})
    if not target or target.casefold() not in lookup:
        raise SGFLError(f"Select a valid target for {profile}. Choices are {', '.join(choices) or 'none'}.")
    return [lookup[target.casefold()]]


def scenarios(config):
    exe = command()
    result = [{
        "name": "default", "profile": None, "target": None, "mode": "Server",
        "description": config.get("description") or (
            "Run the project's server smoke check." if config.get("test") else "Verify local Studio Play startup."
        ),
        "command": f"{exe} test --json",
    }]
    for name, item in config.get("profiles", {}).items():
        for target in targets(item) or [None]:
            flags = f"--profile {name}" + (f" --target {target}" if target else "")
            result.append({
                "name": f"{name}/{target}" if target else name,
                "description": item.get("description", ""),
                "profile": name, "target": target,
                "aliases": [k for k, v in item.get("aliases", {}).items() if v == target],
                "mode": "Client" if item.get("clientTest") else "Server",
                "editableAssets": item.get("editableAssets", False),
                "command": f"{exe} test {flags} --json",
                "interactive": f"{exe} headless --play {flags} --json",
            })
    return result


def inspectProject(config, files=(), expect=None):
    operations._loadAssetTable()
    project = json.loads(Path("default.project.json").read_bytes())
    if not isinstance(project, dict):
        raise SGFLError("Expected a project object in default.project.json.")
    exe = command()
    return {
        "schemaVersion": 1, "project": project.get("name") or Path.cwd().name, "root": str(Path.cwd()),
        "checkout": checkout.context(files, expect),
        "capabilities": {"localBuild": True, "headless": True, "profiles": list(config.get("profiles", {})),
                         "editableAssets": any(p.get("editableAssets") for p in config.get("profiles", {}).values())},
        "toolchain": {"lune": lune.VERSION, "rojoOnPath": bool(shutil.which("rojo")),
                      "studio": "Requires a signed-in headless Studio with MCP enabled. Connection not probed."},
        "tests": scenarios(config),
        "commands": {"build": f"{exe} build --local --json", "headless": f"{exe} headless --play --json",
                     "sessions": f"{exe} sessions --json", "stop": f"{exe} stop <id>",
                     "claim": f"{exe} claim --owner NAME PATH...", "release": f"{exe} claim --done",
                     "snapshot": f"{exe} inspect --file PATH --json",
                     "recheck": f"{exe} inspect --file PATH --expect SNAPSHOT --json"},
        "guidance": "Share the active checkout and existing Rojo server. For edits, use commands.claim, "
                    "snapshot and recheck before writing. Reconcile overlaps and release your claim when done. "
                    "Run the listed test for the requested target. Tests close their own sessions. "
                    "Stop only your own sessions. Report changes, results and unresolved conflicts at handoff. "
                    "Leave shared Git state and publishing to the user.",
    }

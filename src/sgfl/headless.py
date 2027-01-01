"""Manage isolated local Studio sessions through the installed StudioMCP proxy."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Optional
import uuid

from . import activity, checkout, discovery, local, operations, proctree
from .util import SGFLError, announceStep, warn


def _public(record):
    result = dict(record)
    result["mine"] = result.pop("creator", None) == activity.creator()
    return result


def _directory(sessionId):
    if not re.fullmatch("[0-9a-f]{12}", sessionId):
        raise SGFLError("Expected the session ID printed by sgfl sessions.")
    return local.stateDir() / "sessions" / sessionId


def _place(sessionId):
    return _directory(sessionId) / f"sgfl-{sessionId}.rbxl"


def _save(record):
    local.atomicWrite(_directory(record["id"]) / "session.json", json.dumps(record).encode())


def _read(sessionId):
    directory = _directory(sessionId)
    try:
        record = json.loads((directory / "session.json").read_bytes())
        if (directory.is_symlink() or record["id"] != sessionId or record["file"] != str(_place(sessionId))
                or not isinstance(record["created"], (int, float))
                or not all(isinstance(record[k], str) for k in ("owner", "project", "revision", "sha256"))
                or not (record["studio_id"] is None or isinstance(record["studio_id"], str))):
            raise ValueError("session file path mismatch")
        return record
    except (OSError, ValueError, TypeError, KeyError) as err:
        raise SGFLError(f"Unknown or invalid SGFL session {sessionId}.", details=str(err)) from err


def _matches(record, studio):
    # Headless close saves automatically. Refuse even an ID match if Studio
    # has switched files or no longer identifies this as our local copy.
    return (studio.get("id") == record["studio_id"]
            and studio.get("headless") is True and studio.get("persistedToCloud") is False
            and not studio.get("teamCreate") and not studio.get("placeId")
            and studio.get("file") in (record["file"], Path(record["file"]).name))


def _find(record, studios):
    for studio in studios:
        if studio["id"] == record["studio_id"]:
            if not _matches(record, studio):
                raise SGFLError(f"Studio identity changed for {record['id']}. Refusing to control it.")
            return studio
    return None


def _wait(client, record, mode, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        studios = client.studios()
        # After close_place acknowledges a save the ID can linger briefly
        # without a file. Never send another command to that transient state.
        if mode is None:
            if all(s["id"] != record["studio_id"] for s in studios):
                return
        elif (_find(record, studios) or {}).get("mode") == mode:
            return
        if time.monotonic() >= deadline:
            raise SGFLError(f"Session {record['id']} did not reach {mode or 'closed'} within {timeout}s.")
        time.sleep(0.25)


def sessions(client, studios=None):
    if studios is None:
        studios = client.studios()
    result = []
    for meta in sorted((local.stateDir() / "sessions").glob("*/session.json")):
        try:
            record = _read(meta.parent.name)
            studio = _find(record, studios)
            mine = record.get("creator") == activity.creator()
            if mine and not studio and not record["studio_id"]:
                # Recover an interrupted open only by the exact generated name.
                candidates = [s for s in studios if _matches({**record, "studio_id": s["id"]}, s)]
                if len(candidates) == 1:
                    studio = candidates[0]
                    record["studio_id"] = studio["id"]
                    _save(record)
            if studio:
                record["mode"] = studio["mode"]
            else:
                record["mode"] = "Disconnected"
                # An empty discovery can mean MCP is offline. Never reap a live
                # instance or infer ownership from its age.
                file = Path(record["file"])
                if (mine and studios and time.time() - record["created"] > 86400
                        and not Path(str(file) + ".lock").exists()
                        and not any(s.get("file") in (str(file), file.name) for s in studios)):
                    shutil.rmtree(meta.parent, ignore_errors=True)
                    continue
            result.append(_public(record))
        except SGFLError as err:
            warn(err.message)
    return result


def _launcher(studio):
    return (studio.get("headless") is True and studio.get("state") == "Place is not open"
            and not studio.get("file") and not studio.get("placeId") and not studio.get("teamCreate"))


def _newHost(client, previous):
    binary = os.environ.get("SGFL_STUDIO")
    if not binary and sys.platform == "darwin":
        binary = "/Applications/RobloxStudio.app/Contents/MacOS/RobloxStudio"
    if not binary or not Path(binary).is_absolute() or not Path(binary).is_file():
        raise SGFLError("No free headless Studio host.",
                        suggestions=["Start Roblox Studio with --headless or set SGFL_STUDIO to its absolute executable path."])
    announceStep("Starting a reusable headless Studio host.")
    process = subprocess.Popen(
        [binary, "--headless"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, **proctree.detachedKwargs(),
    )
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        for studio in client.studios():
            if studio["id"] not in previous and _launcher(studio):
                return studio["id"]
        if process.poll() is not None:
            break
        time.sleep(0.5)
    raise SGFLError("Studio did not register a headless host. Check Studio sign-in and MCP access.")


def _open(client, record):
    studios = client.studios()
    known = {s["id"] for s in studios}
    busy = {r.get("host") for r in sessions(client, studios) if r["mode"] != "Disconnected"}
    hosts = [s["id"] for s in studios if _launcher(s) and s["id"] not in busy]
    # A launcher may still look idle while its child is busy. Never close that
    # child to make room. Retry only a definite refusal, not a timed-out open.
    while True:
        host = hosts.pop() if hosts else _newHost(client, known)
        try:
            response = client.call("open_place", studio_id=host, file_path=record["file"])
        except SGFLError as err:
            if host in known and "already has a place open" in err.message:
                continue
            raise
        if host in known and "already has a place open" in response:
            continue
        try:
            opened = json.loads(response)
        except ValueError as err:
            raise SGFLError("Studio could not open the local place.", details=response) from err
        if (not isinstance(opened, dict) or opened.get("opened") is not True
                or opened.get("headless") is not True or not opened.get("studio_id")
                or opened["studio_id"] in known or opened["studio_id"] == host
                or Path(opened.get("file_path", "")).resolve() != Path(record["file"])):
            raise SGFLError("Studio did not confirm a new headless session for the disposable file.")
        record.update(studio_id=opened["studio_id"], host=host)
        _save(record)
        _wait(client, record, "Edit")
        return


def stop(client, sessionId):
    record = _read(sessionId)
    if record.get("creator") != activity.creator():
        raise SGFLError(f"Session {sessionId} was not created by this agent. Leaving it open.")
    studio = _find(record, client.studios())
    if not studio:
        raise SGFLError(f"Session {sessionId} is not connected. No Studio was closed.")
    if studio["mode"] == "Play":
        client.call("start_stop_play", studio_id=studio["id"], is_start=False)
        _wait(client, record, "Edit")
    elif studio["mode"] != "Edit":
        raise SGFLError(f"Session {sessionId} is busy. Try again when it is in Edit or Play.")
    reply = client.call("close_place", studio_id=studio["id"])
    try:
        closed = json.loads(reply).get("closed")
    except (ValueError, AttributeError):
        closed = False
    if closed is not True:
        raise SGFLError("Studio did not confirm closure. Keeping the session.", details=reply)
    _wait(client, record, None)
    shutil.rmtree(_directory(sessionId))


def _execute(client, record, mode, code, timeout, label):
    # Some Studio builds return script failures as successful text responses.
    # Only accept an explicit result after the whole check ran.
    marker = "SGFL_OK_" + uuid.uuid4().hex
    target = json.dumps(record["target"]) if record["target"] else "nil"
    wrapped = (
        f"local sgfl = {{target = {target}}}\n"
        "local function check()\n" + code + "\nend\nlocal result = check()\n"
        'assert(result ~= false, "Studio check returned false")\n'
        f'return "{marker}" .. tostring(result or "passed")'
    )
    reply = client.call("execute_luau", studio_id=record["studio_id"], code=wrapped,
                        datamodel_type=mode, timeout=timeout)
    if not reply.startswith(marker):
        raise SGFLError(f"Studio check failed in {label}.", details=reply)
    return reply[len(marker):]


def launch(client, config, *, play=False, owner=None, cloud: Optional[Path] = None, profile=None, target=None):
    target = discovery.select(config, profile, target, cloud=cloud)[0]
    item = config.get("profiles", {}).get(profile, {})
    prepare = item.get("prepare")
    code = Path(prepare).read_text(encoding="utf-8") if prepare else None
    if item.get("editableAssets"):
        library = (local.DRIVER.parent / "editable.luau").read_text(encoding="utf-8")
        code = "sgfl.assets = (function()\n" + library + "\nend)()\n" + code
    sessionId = uuid.uuid4().hex[:12]
    directory = _directory(sessionId)
    directory.mkdir(mode=0o700, parents=True)
    place = _place(sessionId)
    try:
        if cloud:
            data = operations._readArtifact(str(cloud))
            local.atomicWrite(place, data)
            digest = operations._artifactDigest(data)
            source = str(cloud.resolve())
        else:
            digest = local.buildLocal(place, config)["sha256"]
            source = "local"
        record = {
            "id": sessionId, "studio_id": None, "owner": activity.label(owner),
            "project": str(Path.cwd()), "revision": checkout.revision() if not cloud else "unknown",
            "creator": activity.creator(),
            "source": source, "sha256": digest, "file": str(place), "created": time.time(), "profile": profile,
            "target": target,
        }
        _save(record)
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    try:
        _open(client, record)
        if prepare:
            announceStep(f"Preparing the disposable Edit session with {prepare}.")
            announceStep(_execute(client, record, "Edit", code, 180, prepare))
            _wait(client, record, "Edit")
        if play:
            client.call("start_stop_play", studio_id=record["studio_id"], is_start=True)
            _wait(client, record, "Play")
        return _public({**record, "mode": "Play" if play else "Edit"})
    except BaseException:
        if record["studio_id"]:
            try:
                stop(client, sessionId)
            except SGFLError as err:
                warn(err.message)
        if directory.exists():
            warn(f"Kept {sessionId} for recovery. Check sgfl sessions before retrying.")
        raise


def runTest(client, config, script, *, cloud=None, clientSide=False, timeout=30, logs=False,
            profile=None, target=None):
    item = config.get("profiles", {}).get(profile, {})
    if not script and item.get("clientTest"):
        script, clientSide = item["clientTest"], True
    elif not script and item.get("serverTest"):
        script, clientSide = item["serverTest"], False
    script = script or config.get("test")
    code = Path(script).read_text(encoding="utf-8") if script else (
        'assert(game:GetService("RunService"):IsRunning() and game.PlaceId == 0)\n'
        'return "Local Play started"'
    )
    record = launch(client, config, play=True, cloud=cloud, profile=profile, target=target)
    try:
        mode = "Client" if clientSide else "Server"
        message = _execute(client, record, mode, code, timeout, script or "Play")
        try:
            details = json.loads(message)
        except ValueError:
            details = message
        return {"passed": True, "profile": profile, "target": target, "mode": mode, "result": details,
                "revision": record["revision"], "sha256": record["sha256"]}
    finally:
        try:
            if logs:
                print(client.call("get_console_output", studio_id=record["studio_id"]))
        finally:
            stop(client, record["id"])


def runChecks(client, config, *, script=None, profile=None, target=None, allTargets=False, **options):
    choices = discovery.select(config, profile, target, allTargets=allTargets, cloud=options.get("cloud"))
    results = []
    for selected in choices:
        if selected:
            announceStep(f"Running {profile} for {selected}.")
        results.append(runTest(client, config, script, profile=profile, target=selected, **options))
    return {"passed": True, "tests": results}

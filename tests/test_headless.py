"""Session lifecycle tests with no Studio or network access."""

import json
from pathlib import Path
import re
import time

import pytest
from typer.testing import CliRunner

from sgfl import headless, local, studio_mcp
from sgfl.cli import app
from sgfl.util import SGFLError


class FakeStudio:
    def __init__(self):
        self.calls = []
        self.instances = {
            "desktop": {"mode": "Edit", "placeId": 123},
            "other": {"headless": True, "mode": "Play", "file": "someone.rbxl", "persistedToCloud": False},
            "free": {"headless": True, "state": "Place is not open"},
            "busy": {"headless": True, "state": "Place is not open"},
        }
        self.next = 0
        self.error = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def studios(self):
        return [dict(s, id=id) for id, s in self.instances.items()]

    def call(self, name, studio_id, **args):
        self.calls.append((name, studio_id, args))
        assert studio_id not in ("desktop", "other")
        studio = self.instances[studio_id]
        if name == "open_place":
            if studio_id == "busy":
                raise SGFLError("Studio already has a place open in a headless session.")
            self.next += 1
            id = f"new{self.next}"
            file = Path(args["file_path"])
            assert file.is_absolute() and file.read_bytes().startswith(b"<roblox!")
            self.instances[id] = dict(headless=True, persistedToCloud=False, file=file.name, mode="Edit")
            return json.dumps(dict(opened=True, headless=True, file_path=str(file), studio_id=id))
        if name == "start_stop_play":
            studio["mode"] = "Play" if args["is_start"] else "Edit"
            return "OK"
        if name == "execute_luau":
            assert studio["mode"] == ("Edit" if args["datamodel_type"] == "Edit" else "Play")
            if isinstance(self.error, Exception):
                raise self.error
            return self.error or re.search("SGFL_OK_[a-f0-9]+", args["code"])[0] + "checked"
        if name == "get_console_output":
            return "pilot ready"
        if name == "close_place":
            assert studio["mode"] == "Edit"
            if self.error == "cannot close":
                return "Save failed"
            del self.instances[studio_id]
            return '{"closed":true}'
        pytest.fail(name)


@pytest.fixture
def client(isolatedCwd, monkeypatch):
    monkeypatch.setenv("SGFL_LOCAL_DIR", str(isolatedCwd / "local"))
    proxy = FakeStudio()
    monkeypatch.setattr(studio_mcp, "StudioMCP", lambda: proxy)
    monkeypatch.setattr(headless, "_newHost", lambda *a: pytest.fail("unexpected host launch"))

    def build(path, config):
        print("local build progress")
        path.write_bytes(b"<roblox!local")
        return {"sha256": "abc"}

    monkeypatch.setattr(local, "buildLocal", build)
    return proxy


def test_multiple_agents_and_cloud_artifact_isolation(client):
    runner = CliRunner()
    result = runner.invoke(app, ["headless", "--play", "--owner", "pilot", "--json"])
    assert result.exit_code == 0, result.output
    first = json.loads(result.stdout)
    assert first["mode"] == "Play" and first["owner"] == "pilot"
    assert first["studio_id"] == "new1"
    assert client.calls[0][1] == "busy" and client.calls[1][1] == "free"
    client.instances["another"] = dict(headless=True, state="Place is not open")
    original = Path("release.rbxl")
    original.write_bytes(b"<roblox!release")
    second = headless.launch(client, {}, cloud=original)
    assert second["revision"] == "unknown"
    assert second["file"] != first["file"]
    Path(second["file"]).write_bytes(b"implicit Studio save")
    assert original.read_bytes() == b"<roblox!release"
    records = json.loads(runner.invoke(app, ["sessions", "--json"]).stdout)
    assert {s["studio_id"] for s in records} == {"new1", "new2"}
    assert runner.invoke(app, ["stop", second["id"]]).exit_code == 0
    assert client.instances["new1"]["mode"] == "Play"
    assert not Path(second["file"]).exists()
    headless.stop(client, first["id"])
    assert headless.sessions(client) == []
    assert client.instances["other"]["mode"] == "Play"


@pytest.mark.parametrize("change", [
    {"headless": False}, {"file": "unrelated.rbxl"}, {"persistedToCloud": True},
    {"teamCreate": True}, {"placeId": 123},
])
def test_wrong_identity_is_never_stopped_or_closed(client, change):
    entry = headless.launch(client, {}, play=True)
    client.instances[entry["studio_id"]].update(change)
    client.calls.clear()
    with pytest.raises(SGFLError, match="identity"):
        headless.stop(client, entry["id"])
    with pytest.raises(SGFLError):
        headless.stop(client, "../other")
    assert not client.calls
    assert Path(entry["file"]).exists()


def test_failed_close_retains_record_and_file(client):
    entry = headless.launch(client, {})
    client.error = "cannot close"
    with pytest.raises(SGFLError, match="closure"):
        headless.stop(client, entry["id"])
    assert headless.sessions(client)[0]["id"] == entry["id"]
    assert Path(entry["file"]).exists()


@pytest.mark.parametrize("error", [None, "script failed", SGFLError("proxy timed out")])
def test_ephemeral_test_always_closes_and_errors_cannot_pass(client, error):
    client.error = error
    Path("check.luau").write_text("return 'checked'")
    result = CliRunner().invoke(app, ["test", "check.luau", "--client", "--timeout", "8", "--logs"])
    assert result.exit_code == (1 if error else 0), result.output
    assert "pilot ready" in result.output
    assert ("PASS checked" in result.output) is (not error)
    assert headless.sessions(client) == []
    _, id, args = next(call for call in client.calls if call[0] == "execute_luau")
    assert id == "new1" and args["timeout"] == 8 and args["datamodel_type"] == "Client"


def test_recover_interrupted_open_and_reap_only_disconnected_copies(client):
    record = headless._read(headless.launch(client, {})["id"])
    record.update(studio_id=None, created=time.time() - 90000)
    headless._save(record)
    assert headless.sessions(client)[0]["studio_id"] == "new1"
    assert headless.sessions(client, [])[0]["mode"] == "Disconnected"
    del client.instances["new1"]
    lock = Path(record["file"] + ".lock")
    lock.touch()
    assert headless.sessions(client)[0]["mode"] == "Disconnected"
    lock.unlink()
    assert headless.sessions(client) == []
    assert not Path(record["file"]).exists()


def test_same_label_does_not_allow_cross_agent_stop_or_cleanup(client, monkeypatch):
    monkeypatch.setenv("SGFL_AGENT_ID", "pilot-a")
    entry = headless.launch(client, {}, play=True, owner="physics")
    assert entry["mine"] and "creator" not in entry
    record = headless._read(entry["id"])
    record["created"] -= 90000
    headless._save(record)
    monkeypatch.setenv("SGFL_AGENT_ID", "pilot-b")
    monkeypatch.setenv("SGFL_OWNER", "physics")
    assert not headless.sessions(client)[0]["mine"]
    client.calls.clear()
    with pytest.raises(SGFLError, match="not created by this agent"):
        headless.stop(client, entry["id"])
    assert not client.calls
    headless.sessions(client, [{"id": "other"}])
    assert Path(entry["file"]).exists()
    monkeypatch.setenv("SGFL_AGENT_ID", "pilot-a")
    headless.stop(client, entry["id"])


def test_launch_new_host_only_accepts_new_empty_headless_instance(monkeypatch, tmp_path):
    client = FakeStudio()
    previous = set(client.instances)
    binary = tmp_path / "Studio"
    binary.touch()
    monkeypatch.setenv("SGFL_STUDIO", str(binary))

    def spawn(command, **kwargs):
        assert command == [str(binary), "--headless"]
        client.instances["ordinary"] = {"state": "Place is not open"}
        client.instances["new"] = {"headless": True, "state": "Place is not open"}

    monkeypatch.setattr(headless.subprocess, "Popen", spawn)
    assert headless._newHost(client, previous) == "new"


def test_profile_prepares_only_disposable_edit_then_checks_play_client(client):
    Path("prepare.luau").write_text("return 'prepared'")
    Path("check.luau").write_text("return 'done'")
    Path("sgfl.local.json").write_text(json.dumps({"profiles": {
        "flight": {"prepare": "prepare.luau", "clientTest": "check.luau"}
    }}))
    runner = CliRunner()
    assert runner.invoke(app, ["test", "--profile", "missing"]).exit_code == 1
    assert runner.invoke(app, ["test", "--profile", "flight", "--cloud", "prod.rbxl"]).exit_code == 1
    assert not client.calls
    result = runner.invoke(app, ["test", "--profile", "flight"])
    assert result.exit_code == 0, result.output
    assert [args["datamodel_type"] for call, _, args in client.calls if call == "execute_luau"] == ["Edit", "Client"]
    assert headless.sessions(client) == []
    client.calls.clear()
    client.error = "preparation failed"
    assert runner.invoke(app, ["test", "--profile", "flight"]).exit_code == 1
    assert not any(name == "start_stop_play" for name, _, _ in client.calls)
    assert headless.sessions(client) == []


def test_json_results_include_canonical_target_for_each_isolated_session(client):
    Path("prepare.luau").write_text("return true")
    Path("server.luau").write_text("return sgfl.target")
    Path("sgfl.local.json").write_text(json.dumps({"profiles": {
        "load": {"prepare": "prepare.luau", "serverTest": "server.luau",
                 "targets": ["Small", "Large"], "aliases": {"big": "Large"}}
    }}))
    runner = CliRunner()
    args = ["test", "--json", "--profile", "load"]
    for suffix in ([], ["--target", "bad"], ["--target", "big", "--all"]):
        failed = runner.invoke(app, args + suffix)
        assert failed.exit_code and "error" in json.loads(failed.stdout)
        assert not client.calls
    result = runner.invoke(app, args + ["--target", "big"])
    assert json.loads(result.stdout)["tests"][0]["target"] == "Large"
    result = runner.invoke(app, args + ["--all"])
    tests = json.loads(result.stdout)["tests"]
    assert [t["target"] for t in tests] == ["Small", "Large"]
    assert all(t["passed"] and t["mode"] == "Server" for t in tests)
    assert client.next == 3 and headless.sessions(client) == []
    for name, session, kwargs in client.calls:
        if name == "execute_luau":
            expected = "Small" if session == "new2" else "Large"
            assert f'target = "{expected}"' in kwargs["code"]

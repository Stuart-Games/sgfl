"""The cache and offline guarantees do not require a Roblox installation."""

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from sgfl import cloud, local, lune, operations, sgfl, sidecar
from sgfl.cli import app
from sgfl.util import SGFLError


@pytest.fixture
def project(isolatedCwd, monkeypatch):
    monkeypatch.setenv("SGFL_LOCAL_DIR", str(isolatedCwd / "state"))
    Path("assets.json").write_text(json.dumps({
        "$version": 2,
        "Workspace": {"folder": "map", "robloxPath": "Workspace", "mode": "children"},
        "RemoteSignals": {"folder": "assets", "robloxPath": "ReplicatedStorage.RemoteSignals"},
    }))
    Path("default.project.json").write_text(json.dumps({
        "name": "Test", "tree": {"$className": "DataModel", "ReplicatedStorage": {"Code": {"$path": "src"}}}
    }))
    Path("src").mkdir()
    Path("src/init.luau").write_text("return 123")
    Path("map").mkdir()
    Path("map/Workspace.sgfl").write_bytes(
        b"[.] Workspace\nStreamingEnabled = true\n\n[!sidecar .]\nStreamingMinRadius = 64\n"
    )
    Path("map/Target.sgfl").write_bytes(b"[.] Folder\n@Attr.Example = 17\n")
    Path("assets").mkdir()
    Path("assets/RemoteSignals.sgfl").write_bytes(
        b"[.] Folder\n\n[Signal] RemoteEvent\n\n[Link] ObjectValue\nValue = Ref(game/Workspace/Target)\n"
    )
    Path("Place.rbxl").write_bytes(b"do not touch")
    Path("postapply.luau").write_text('''return function(root)
        local R = root:GetService("ReplicatedStorage")
        assert(R.Code.Source:find("123"))
        assert(R.RemoteSignals.Signal.ClassName == "RemoteEvent")
        assert(R.RemoteSignals.Link.Value == root.Workspace.Target)
        assert(root.Workspace.Target:GetAttribute("Example") == 17)
    end
    ''')
    return isolatedCwd


@pytest.fixture
def stub(project, monkeypatch):
    # Simulate pinned tools on every test platform.
    Path("rokit.toml").write_text('[tools]\nlune = "org/lune@0.11.1"\nrojo = "org/rojo@7.7.0"\n')
    monkeypatch.setattr(shutil, "which", lambda tool: sys.executable)
    calls = []

    def rojo(output):
        assert Path(output).name == "base.rbxl"
        calls.append("rojo")
        Path(output).write_bytes(b"base")

    def apply(work, script, container, patches, mounts):
        assert (work / "base.rbxl").read_bytes() in (b"base", b"changed")
        assert patches["Workspace", "StreamingMinRadius"] == [64]
        calls.append("lune")
        return sidecar.MAGIC + b"local", {"warnings": ["test omission"], "entries": 2, "patched": 1}

    monkeypatch.setattr(operations, "_runRojoBuild", rojo)
    monkeypatch.setattr(local, "_apply", apply)
    return calls


def test_local_cli_offline_and_atomic(stub, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("local commands must not access cloud, env or shared project setup")

    for name in ("checkForUpdates", "syncClaudeConventions", "loadCredentials", "loadConfig", "buildArtifact"):
        monkeypatch.setattr(sgfl, name, forbidden)
    monkeypatch.setattr(cloud, "buildFinalPlace", forbidden)
    runner = CliRunner()
    result = runner.invoke(app, ["build", "--local"])
    assert result.exit_code == 0, result.output
    assert Path("dist/local.rbxl").read_bytes() == sidecar.MAGIC + b"local"
    assert not Path("dist/place.rbxl").exists()
    assert Path("Place.rbxl").read_bytes() == b"do not touch"
    Path("dist/local.rbxl").write_bytes(b"user edit")
    result = runner.invoke(app, ["build", "--local", "--fail-on-warn"])
    assert result.exit_code == 1 and "test omission" in result.output
    assert Path("dist/local.rbxl").read_bytes() == b"user edit"
    assert stub == ["rojo", "lune"]
    for args in ([], ["prod", "--local"], ["prod", "--config", "bad"], ["--local", "--no-build"]):
        assert runner.invoke(app, ["build"] + args).exit_code == 2


def test_cache_tracks_exact_inputs_replays_warnings_and_checks_bytes(stub):
    out = Path("out.rbxl")
    config = {"mounts": [{"parent": "ServerStorage", "file": "extra.rbxm"}]}
    Path("extra.rbxm").write_bytes(b"mount")
    assert not local.buildLocal(out, config)["cached"]
    out.write_bytes(b"Studio saved here")
    Path("assets/unused.sgfl.rbxm").write_bytes(b"inert")
    assert local.buildLocal(out, config)["cached"]
    assert out.read_bytes() == sidecar.MAGIC + b"local"
    assert stub == ["rojo", "lune"]
    for path in ("src/init.luau", "map/New.sgfl.rbxm", "postapply.luau", "extra.rbxm", "rokit.toml"):
        with Path(path).open("ab") as stream:
            stream.write(b"\n")
        assert not local.buildLocal(out, config)["cached"], path
    Path("map/New.sgfl.rbxm").unlink()
    assert not local.buildLocal(out, config)["cached"]
    assert not local.buildLocal(out, config, noCache=True)["cached"]
    next(Path("state/cache").glob("*/place.rbxl")).write_bytes(sidecar.MAGIC + b"broken")
    assert not local.buildLocal(out, config)["cached"]


def test_nested_projects_and_untracked_inputs(stub):
    Path("src/default.project.json").write_text('{"tree":{"Other":{"$path":"sub/file.luau"}}}')
    Path("src/sub").mkdir()
    Path("src/sub/file.luau").write_text("return 1")
    key = local._sourceKey()
    assert key
    Path("src/sub/file.luau").write_text("return 2")
    assert local._sourceKey() != key
    Path("wally.toml").touch()
    assert local._sourceKey() is None


def test_mid_build_edits_not_cached(stub, monkeypatch):
    monkeypatch.setattr(operations, "_runRojoBuild", lambda output: Path("src/new.luau").touch())
    with pytest.raises(SGFLError, match="changed"):
        local.buildLocal(Path("output.rbxl"), {})
    assert not list(Path("state").rglob("*.rbxl"))


def test_unpinned_toolchain_checks_rojo_bytes_and_lune_version(stub, monkeypatch):
    Path("rokit.toml").unlink()
    output = Path("out.rbxl")
    assert not local.buildLocal(output, {})["cached"]
    assert local.buildLocal(output, {})["cached"]
    assert stub == ["rojo", "lune", "rojo"]
    monkeypatch.setattr(lune, "VERSION", "updated lune")
    assert not local.buildLocal(output, {})["cached"]
    monkeypatch.setattr(operations, "_runRojoBuild", lambda path: Path(path).write_bytes(b"changed"))
    assert not local.buildLocal(output, {})["cached"]


def test_invalid_config_locks_and_crlf_fail_before_running_tools(stub):
    for value in ({"typo": True}, {"mounts": [{"parent": "Workspace", "file": "file.txt"}]}):
        Path("sgfl.local.json").write_text(json.dumps(value))
        with pytest.raises(SGFLError, match="sgfl.local.json"):
            local.readConfig(None)
    Path("out.rbxl.lock").touch()
    for name in ("Place.rbxl", "out.rbxl", "not-a-place.txt"):
        with pytest.raises(SGFLError):
            local.buildLocal(Path(name), {})
    Path("map/Workspace.sgfl").write_bytes(b"[.] Workspace\r\n")
    with pytest.raises(SGFLError, match="CRLF"):
        local.buildLocal(Path("other.rbxl"), {})
    assert not stub


@pytest.fixture
def realTools(project, monkeypatch):
    monkeypatch.setenv("SGFL_OFFLINE", "1")
    Path("rokit.toml").write_text(f'[tools]\nlune = "lune-org/lune@{lune.VERSION}"\nrojo = "rojo-rbx/rojo@7.7.0"\n')
    if not shutil.which("rojo") or subprocess.run(["rojo", "--version"], capture_output=True).returncode:
        pytest.skip("needs Rojo")
    try:
        lune.executable(local.stateDir())
    except SGFLError as err:
        if "unavailable offline" in err.message:
            pytest.skip(str(err))
        raise


def test_real_apply_with_postapply_refs_and_failure_preserves_previous_build(realTools):
    out = Path("assembled.rbxl")
    info = local.buildLocal(out, {}, failOnWarn=True)
    assert info["entries"] == 2 and info["patched"] == 1
    data = out.read_bytes()
    key = ("Workspace", "StreamingMinRadius")
    assert sidecar.extract(data, {key: 0x03})[0][key]["values"] == [64]
    Path("postapply.luau").write_text('return function() error("broken hook") end')
    with pytest.raises(SGFLError) as err:
        local.buildLocal(out, {})
    assert "broken hook" in (err.value.stderr or "") + (err.value.stdout or "")
    Path("postapply.luau").unlink()
    Path("map/Target.sgfl").unlink()
    with pytest.raises(SGFLError, match="Unresolved"):
        local.buildLocal(out, {})
    assert out.read_bytes() == data
    assert Path("Place.rbxl").read_bytes() == b"do not touch"


@pytest.mark.parametrize("engine_owned", [True, False])
def test_local_apply_respects_default_player_module_ownership(realTools, engine_owned):
    # A saved entry from before 2.15.1 may contain the engine's injected copy.
    settings = Path("assets.json")
    table = json.loads(settings.read_text())
    table["StarterPlayer"] = {"robloxPath": "StarterPlayer", "folder": "assets"}
    settings.write_text(json.dumps(table))
    flag = str(engine_owned).lower()
    Path("assets/StarterPlayer.sgfl").write_bytes(
        f"[.] StarterPlayer\nCreateDefaultPlayerModule = {flag}\n\n[PlayerModule] ModuleScript\n".encode()
    )
    Path("postapply.luau").write_text(f"""
        return function(root)
            local module = root:GetService("StarterPlayer"):FindFirstChild("PlayerModule")
            assert((module == nil) == {flag}, "incorrect PlayerModule ownership")
        end
    """)
    assert local.buildLocal(Path("out.rbxl"), {}, failOnWarn=True)["entries"] == 3


def test_lune_fallbacks_write_verified_properties_and_reject_unrecognised_values(realTools):
    settings = Path("assets.json")
    table = json.loads(settings.read_text())
    for name in ("Lighting", "StarterGui"):
        table[name] = {"robloxPath": name, "folder": "assets"}
    settings.write_text(json.dumps(table))
    Path("assets/Lighting.sgfl").write_bytes(
        b"[.] Lighting\nLightAttenuationMode = Enum.LightAttenuationMode.Legacy\n"
        b"\n[Atmosphere] Atmosphere\nStartDistance = 73.5\n"
    )
    Path("assets/StarterGui.sgfl").write_bytes(
        b"[.] StarterGui\nInteractionMode = Enum.UIInteractionMode.AllowUserChoice\n"
    )
    workspace = Path("map/Workspace.sgfl")
    workspace.write_bytes(
        b"[.] Workspace\nExplorerIconContent = Content()\n"
        b"ReplicationFrequency = Enum.ReplicationMode.Automatic\n"
        b"ReplicationThroughput = Enum.ReplicationMode.Automatic\n"
    )
    expected = {
        ("Workspace", "ReplicationFrequency"): 0x12,
        ("Workspace", "ReplicationThroughput"): 0x12,
        ("StarterGui", "InteractionMode"): 0x12,
        ("Lighting", "LightAttenuationMode"): 0x12,
        ("Atmosphere", "StartDistance"): 0x04,
    }
    out = Path("out.rbxl")
    assert local.buildLocal(out, {}, failOnWarn=True)["patched"] == 6
    data = out.read_bytes()
    props, problems = sidecar.extract(data, expected)
    assert not problems
    for key, value in props.items():
        assert value["values"] == ([73.5] if key[0] == "Atmosphere" else [0])
    assert b"ExplorerIconContent" + sidecar.LOCAL_EMPTY["Workspace", "ExplorerIconContent"] in data
    workspace.write_bytes(workspace.read_bytes().replace(b".Automatic", b".Unknown"))
    with pytest.raises(SGFLError, match="--fail-on-warn"):
        local.buildLocal(out, {}, failOnWarn=True)
    assert out.read_bytes() == data

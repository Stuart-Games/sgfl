"""Agent discovery needs neither Studio nor an environment or cloud key."""
import json
from pathlib import Path
import sys

import pytest
from typer.testing import CliRunner

from sgfl import agents, discovery, local, operations, sgfl, util
from sgfl.cli import app
from sgfl.util import SGFLError


@pytest.fixture
def harbour(isolatedCwd):
    Path("default.project.json").write_text('{"name":"Harbour", "tree":{"$className":"DataModel"}}')
    Path("assets.json").write_text("{}")
    for name in ("Tug", "Sail", "Excluded"):
        folder = Path("ships") / name
        folder.mkdir(parents=True)
        if name != "Excluded":
            (folder / "hull.luau").touch()
    item = {
        "description": "Test buoyancy",
        "serverTest": "buoyancy.luau",
        "targets": {"directory": "ships", "requires": "hull.luau"},
        "aliases": {"boat": "Tug"},
        "defaultTarget": "Sail",
    }
    config = {"profiles": {"float": item}}
    Path("sgfl.local.json").write_text(json.dumps(config))
    return config


@pytest.fixture
def start(harbour, monkeypatch):
    """Exercise the real CLI up to compilation, with no credentials or Roblox calls."""
    monkeypatch.setattr(util, "CREDENTIALS_DIR", str(Path.cwd() / "user"))
    monkeypatch.setattr(sgfl, "checkForUpdates", lambda: None)
    monkeypatch.setattr(sgfl, "_loadEnv", lambda *args: None)
    monkeypatch.setattr(operations, "getEnvSafe", lambda key: "dummy")
    monkeypatch.setattr(operations.cloud, "getExecutionKey", lambda: "dummy")
    monkeypatch.setattr("builtins.input", lambda *args: pytest.fail("unexpected prompt"))

    def stopBeforeBuild():
        raise SGFLError("Reached the build step")

    monkeypatch.setattr(operations, "_runRojoBuild", stopBeforeBuild)

    def run(*args):
        result = CliRunner().invoke(app, ["start", *args])
        assert result.exit_code == 1 and "Reached the build step" in result.output, result.output
        return result.output

    return run


def test_start_installs_both_guides_once_without_mcp_or_prompt(start):
    Path("CLAUDE.md").write_text("My custom instructions")
    first = start()
    assert "Created AGENTS.md" in first and "Updated Claude Code instructions" in first
    guides = [Path("AGENTS.md"), Path(util.RULES_GITIGNORE_LINE)]
    assert all("sgfl inspect --json" in p.read_text(encoding="utf-8") for p in guides)
    times = [p.stat().st_mtime_ns for p in guides]
    second = start()
    assert "AGENTS.md" not in second and "Updated Claude Code instructions" not in second
    assert [p.stat().st_mtime_ns for p in guides] == times
    assert Path("CLAUDE.md").read_text() == "My custom instructions"
    assert not Path(".codex").exists()


def test_start_refreshes_after_pull_and_preserves_incoming_notes(start, monkeypatch):
    path = Path("AGENTS.md")

    def pull(command, **kwargs):
        assert command == ["git", "pull"]
        assert not path.exists() and not Path(util.RULES_GITIGNORE_LINE).exists()
        path.write_text("Project rules\n<!-- sgfl:begin -->old<!-- sgfl:end -->\nMore notes\n")

    monkeypatch.setattr(operations, "runCommand", pull)
    assert "Updated the SGFL section in AGENTS.md" in start("--pull")
    assert path.read_text(encoding="utf-8") == "Project rules\n" + agents._GUIDE + "\nMore notes\n"


@pytest.mark.parametrize("content", [b"<!-- sgfl:begin -->", b"<<<<<<< HEAD\nuser edits\n", b"\xff"])
def test_start_warns_and_preserves_unsafe_guides(start, content):
    path = Path("AGENTS.md")
    path.write_bytes(content)
    assert "Skipped automatic SGFL instructions update" in start()
    assert path.read_bytes() == content


def test_help_groups_local_tools_without_changing_command_names():
    result = CliRunner().invoke(app, ["--help"], terminal_width=110)
    assert result.exit_code == 0, result.output
    common, testing = result.stdout.split("Local testing")
    testing, agents_panel = testing.split("Agent tools")
    assert all(name in common for name in ("start", "save", "build", "publish"))
    assert all(name in testing for name in ("test", "headless", "sessions", "stop"))
    assert all(name in agents_panel for name in ("inspect", "claim", "agents", "mcp"))


def test_example_has_runnable_checks_and_targets(monkeypatch):
    monkeypatch.chdir(Path(__file__).resolve().parents[1] / "examples" / "local")
    config = local.readConfig(None)
    assert Path(config["test"]).is_file()
    assert Path(config["profiles"]["shop"]["clientTest"]).is_file()
    assert discovery.select(config, "shop", None, allTargets=True) == ["Compass", "Lantern"]
    result = CliRunner().invoke(app, ["inspect", "--json"])
    assert result.exit_code == 0, result.output
    assert [t["mode"] for t in json.loads(result.stdout)["tests"]] == ["Server", "Client", "Client"]


def test_inventory_is_read_only_and_dynamic(harbour, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["/bin/sgfl@preview"])
    result = CliRunner().invoke(app, ["inspect", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["project"] == "Harbour"
    assert [x["target"] for x in data["tests"]] == [None, "Sail", "Tug"]
    assert data["tests"][2]["command"] == "sgfl@preview test --profile float --target Tug --json"
    assert data["tests"][2]["mode"] == "Server"
    assert not Path("AGENTS.md").exists() and not Path("dist").exists()
    assert discovery.select(harbour, "float", "BOAT") == ["Tug"]
    assert discovery.select(harbour, "float") == ["Sail"]
    Path("ships/Excluded/hull.luau").touch()
    assert discovery.select(harbour, "float", allTargets=True) == ["Excluded", "Sail", "Tug"]


@pytest.mark.parametrize("bad", [
    {"targets": ["A", "a"]},
    {"targets": ["Foo;echo"]},
    {"targets": {"directory": "../", "requires": "hull.luau"}},
    {"targets": {"directory": "ships", "requires": "../../secret"}},
    {"clientTest": "also.luau"},
    {"serverTest": "../secret.luau"},
    {"editableAssets": True},
    {"aliases": {"Tug": "Sail"}},
    {"aliases": {"bad": "missing"}},
    {"defaultTarget": "missing"},
])
def test_reject_invalid_scenarios(harbour, bad):
    item = harbour["profiles"]["float"]
    if "targets" in bad:
        item.pop("defaultTarget")
        item.pop("aliases")
    item.update(bad)
    with pytest.raises(SGFLError):
        discovery.validateProfile("float", item)


def test_unknown_target_cannot_fall_back_to_default(harbour):
    for kwargs in ({"target": "missing"}, {"target": "Tug", "allTargets": True}):
        with pytest.raises(SGFLError):
            discovery.select(harbour, "float", **kwargs)
    with pytest.raises(SGFLError):
        discovery.select(harbour, None, "Tug")


def test_agent_block_preserves_project_content_and_line_endings(harbour):
    path = Path("AGENTS.md")
    path.write_bytes(b"# Project rules\r\n")
    assert agents.syncGuide()
    assert not agents.syncGuide()
    original = path.read_bytes()
    assert original.startswith(b"# Project rules\r\n")
    assert b"inspect --json" in original
    old = original.replace(b"inspect --json", b"old") + b"keep me\r\n"
    path.write_bytes(old)
    assert agents.syncGuide()
    assert path.read_bytes() == original + b"keep me\r\n"
    broken = original + b"<!-- sgfl:end -->\r\n"
    path.write_bytes(broken)
    with pytest.raises(SGFLError):
        agents.syncGuide()
    assert path.read_bytes() == broken


def test_setup_is_explicit_idempotent_and_project_scoped(harbour, monkeypatch):
    monkeypatch.setattr(util, "CREDENTIALS_DIR", str(Path.cwd() / "user"))
    monkeypatch.setattr(agents.shutil, "which", lambda tool: sys.executable)
    runner = CliRunner()
    path = Path(".codex/config.toml")
    assert runner.invoke(app, ["agents"]).exit_code == 0
    assert Path(util.RULES_GITIGNORE_LINE).is_file()
    assert not path.exists()
    assert runner.invoke(app, ["agents", "--codex"]).exit_code == 0
    text = path.read_bytes()
    assert b"[mcp_servers.sgfl]" in text
    assert runner.invoke(app, ["agents", "--codex"]).exit_code == 0
    assert path.read_bytes() == text
    custom = b'[mcp_servers.sgfl]\ncommand="custom"\n'
    path.write_bytes(custom)
    assert runner.invoke(app, ["agents", "--codex"]).exit_code == 1
    assert path.read_bytes() == custom

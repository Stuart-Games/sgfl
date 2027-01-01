"""Shared checkout inspection must leave Git, Rojo and the user's Studio alone."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sgfl import activity, agent_mcp, checkout, local
from sgfl.cli import app
from sgfl.util import SGFLError


def test_status_includes_both_sides_of_edits_and_preserves_path_characters():
    state = checkout._status("\0".join([
        "# branch.oid abc", "# branch.head map", "# branch.upstream origin/map", "# branch.ab +2 -3",
        "1 MM N... 100644 100644 100644 aa bb mixed edit",
        "1 .D N... 100644 100644 000000 aa bb gone",
        "1 A. N... 000000 100644 100644 aa bb added",
        "u UU N... 100644 100644 100644 100644 aa bb cc merge conflict",
        "? new\nfile", "",
    ]))
    assert (state["revision"], state["branch"], state["upstream"]) == ("abc", "map", "origin/map")
    assert (state["ahead"], state["behind"], state["dirty"]) == (2, 3, 5)
    assert state["staged"] == ["mixed edit", "added"]
    assert state["unstaged"] == ["mixed edit", "gone"]
    assert state["untracked"] == ["new\nfile"]
    assert state["conflicts"] == ["merge conflict"]
    assert checkout._status("# branch.head main\0")["ahead"] is None


def test_git_inspection_is_local_and_reports_fetch_activity(isolatedCwd, monkeypatch):
    (isolatedCwd / "FETCH_HEAD").touch()

    def read(cmd, cwd):
        assert cwd == isolatedCwd
        assert cmd[:4] == ["git", "--no-optional-locks", "-c", "core.fsmonitor=false"]
        return {"status": "# branch.oid " + "a"*40 + "\0# branch.head dev\0",
                "log": "101\0Last change\n", "rev-parse": "FETCH_HEAD\n"}[cmd[4]]

    monkeypatch.setattr(checkout, "_read", read)
    state = checkout.gitInfo(isolatedCwd)
    assert state["subject"] == "Last change" and state["commitTime"] == 101
    assert state["fetchHeadTime"] == (isolatedCwd / "FETCH_HEAD").stat().st_mtime
    assert state["upstreamSource"] == "local tracking ref" and not state["hasUpstream"]


def test_peer_matching_across_clone_styles_omits_remote_urls(tmp_path, monkeypatch):
    first, second, third = [tmp_path / n for n in ("main", "older", "different")]
    for path in (first, second, third):
        (path / ".git").mkdir(parents=True)
        (path / "assets.json").touch()
    origins = {first: "git@github.com:Team/Game.git", second: "https://token@github.com/Team/Game",
               third: "https://github.com/Other/Game.git"}

    def git(root, cmd, *args):
        return {"config": origins[root], "branch": "main\n", "rev-parse": "abcd\n"}[cmd]

    monkeypatch.setattr(checkout, "_git", git)
    result = checkout.peers(first, [{"cwd": str(second), "port": 44999}])
    assert result == [{"root": str(second), "branch": "main", "revision": "abcd", "ports": [44999]}]


@pytest.mark.parametrize("source, connected", [("222", True), ("333", None)])
def test_studio_connection_requires_both_socket_ends(tmp_path, monkeypatch, source, connected):
    monkeypatch.setattr(checkout.shutil, "which", lambda _: "lsof")

    def read(cmd):
        if "-d" in cmd:
            return f"p88\nn{tmp_path}\n"
        if "-sTCP:LISTEN" in cmd:
            return "p88\ncrojo\nn127.0.0.1:4000\n"
        return ("p88\ncrojo\nn127.0.0.1:4000->127.0.0.1:222\n"
                f"p89\ncRobloxStudio\nn127.0.0.1:{source}->127.0.0.1:4000\n")

    monkeypatch.setattr(checkout, "_read", read)
    observed = checkout.listeners()
    listener, = observed
    assert listener["studioConnected"] is connected and listener["syncVerified"] is None
    assert checkout.rojo(tmp_path, observed)["status"] == "same-checkout"
    other = tmp_path / "another"
    other.mkdir()
    (other / "default.project.json").write_text('{"servePort":4000,"servePlaceIds":[123]}')
    state = checkout.rojo(other, observed)
    assert state["portConflict"] and state["status"] == "different-checkout"
    assert state["servePlaceIds"] == [123]
    assert checkout.rojo(other, [])["status"] == "unknown"


@pytest.fixture
def game(isolatedCwd, monkeypatch):
    monkeypatch.setenv("SGFL_LOCAL_DIR", str(isolatedCwd / "state"))
    monkeypatch.setattr(checkout, "listeners", lambda: [])
    monkeypatch.setattr(checkout, "_origin", lambda _: "")
    info = checkout._status("# branch.oid abc\0# branch.head main\0? shared\0")
    monkeypatch.setattr(checkout, "gitInfo", lambda _: info.copy())
    Path("default.project.json").write_text('{"name":"Example"}')
    Path("assets.json").write_text("{}")
    Path("shared").write_text("preserve me")
    return info


def test_claims_are_evidence_of_intent_only_and_expire(game, monkeypatch):
    monkeypatch.setenv("SGFL_AGENT_ID", "A")
    a = activity.claim(["shared", "new"], "art")
    assert a["overlaps"] == []
    monkeypatch.setenv("SGFL_AGENT_ID", "B")
    b = agent_mcp.call("claim_files", {"files": ["shared"], "owner": "physics"})
    assert b["overlaps"] == ["shared"]
    info = agent_mcp.call("inspect_project", {"files": ["shared"]})["checkout"]
    assert info["claimConflicts"] == ["shared"] and info["overlaps"] == ["shared"]
    assert {c["owner"] for c in info["claimedFiles"]["shared"]} == {"physics", "art"}
    assert info["changes"] == {"shared": "??"}
    agent_mcp.call("claim_files", {"done": True})
    assert checkout.context()["claims"]["shared"][0]["owner"] == "art"
    monkeypatch.setattr(activity.time, "time", lambda: a["until"] + 1)
    assert checkout.context()["claims"] == {}
    assert Path("shared").read_text() == "preserve me"


def test_recheck_crosses_cli_and_mcp_and_ignores_unrelated_edits(game):
    runner = CliRunner()
    args = ["inspect", "--file", "shared", "--file", "new", "--json"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    snapshot = json.loads(result.stdout)["checkout"]["snapshot"]
    Path("unrelated").touch()
    params = {"files": ["new", "shared"], "expect": snapshot}
    assert agent_mcp.call("inspect_project", params)["checkout"]["snapshot"] == snapshot
    Path("new").touch()
    rejected = runner.invoke(app, args + ["--expect", snapshot])
    assert rejected.exit_code and "reconcile" in json.loads(rejected.stdout)["error"]
    Path("new").unlink()
    game["branch"] = "other"
    with pytest.raises(SGFLError, match="reconcile"):
        agent_mcp.call("inspect_project", params)
    with pytest.raises(SGFLError, match="requires"):
        checkout.context(expect=snapshot)


def test_guard_preserves_an_intervening_write_and_rejects_escapes(game):
    path = Path("shared")
    before = checkout.fingerprint(path)
    path.write_text("another writer")
    with pytest.raises(SGFLError, match="changed"):
        local.atomicWrite(path, b"overwrite", expected=before)
    assert path.read_text() == "another writer"
    for name in ["../elsewhere", ".git/HEAD", str(path.absolute())]:
        with pytest.raises(SGFLError, match="relative"):
            checkout.context([name])


def test_cli_and_mcp_report_the_same_checkout_and_rojo_state(game, monkeypatch):
    observed = [{"port": 34872, "cwd": str(Path.cwd()), "studioConnected": True, "syncVerified": None}]
    monkeypatch.setattr(checkout, "listeners", lambda: observed)
    result = CliRunner().invoke(app, ["inspect", "--json"])
    assert result.exit_code == 0, result.output
    state = json.loads(result.stdout)["checkout"]
    assert state == agent_mcp.call("inspect_project", {})["checkout"]
    assert state["rojo"]["status"] == "same-checkout"
    assert state["rojo"]["listeners"][0]["syncVerified"] is None
    assert state["untracked"] == ["shared"]

import io
import json
from pathlib import Path

import pytest

from sgfl import agent_mcp, headless, local
from sgfl.util import SGFLError


def rpc(method, **params):
    return agent_mcp.respond({"jsonrpc": "2.0", "method": method, "params": params, "id": 1})


def tool(name, **args):
    return rpc("tools/call", name=name, arguments=args)["result"]


def test_stdio_protocol_supports_legacy_and_modern_discovery():
    legacy = rpc("initialize", protocolVersion="2025-06-18")["result"]
    assert legacy["protocolVersion"] == "2025-06-18"
    assert "inspect_project" in legacy["instructions"]
    modern = rpc("server/discover")["result"]
    assert "2026-07-28" in modern["supportedVersions"]
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    inventory = rpc("tools/list", _meta=meta)["result"]
    assert inventory["resultType"] == "complete"
    assert {t["name"] for t in inventory["tools"]} == {
        "inspect_project", "list_test_scenarios", "claim_files", "build_local",
        "start_session", "list_sessions", "stop_session", "run_test",
    }
    assert rpc("unknown")["error"]["code"] == -32601
    assert rpc("ping")["result"] == {}
    assert agent_mcp.respond({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


@pytest.mark.parametrize("name,args", [
    ("publish", {}), ("run_test", {"script": "ad-hoc.luau"}),
    ("start_session", {"cloud": "place.rbxl"}), ("build_local", {"out": "source.rbxl"}),
    ("stop_session", {}), ("run_test", {"timeout": True}), ("run_test", {"timeout": 901}),
    ("start_session", {"play": "yes"}), ("run_test", {"profile": "missing"}),
])
def test_reject_unknown_tools_and_arguments_before_studio(isolatedCwd, name, args, monkeypatch):
    monkeypatch.setattr(agent_mcp.studio_mcp, "StudioMCP", lambda: pytest.fail("unexpected Studio start"))
    assert tool(name, **args)["isError"]


def test_cross_project_close_refused(monkeypatch, isolatedCwd):
    monkeypatch.setattr(headless, "_read", lambda ident: {"project": str(isolatedCwd.parent)})
    assert "different project" in tool("stop_session", id="123456abcdef")["structuredContent"]["error"]


def test_stdio_output_is_exclusively_json_with_errors_and_progress(monkeypatch, isolatedCwd, capsys):
    def build(out, config, **options):
        print("Compiling in a disposable directory")
        assert out == Path("dist/local.rbxl")
        return {"cached": True}
    monkeypatch.setattr(local, "buildLocal", build)
    request = {"jsonrpc": "2.0", "method": "tools/call", "id": 2, "params": {"name": "build_local"}}
    monkeypatch.setattr(agent_mcp.sys, "stdin", io.StringIO("{\n" + json.dumps(request) + "\n"))
    agent_mcp.serve()
    stdio = capsys.readouterr()
    first, second = map(json.loads, stdio.out.splitlines())
    assert first["error"]["code"] == -32700
    assert second["result"]["structuredContent"]["cached"] is True
    assert "Compiling" in stdio.err


def test_mcp_checks_configured_paths_before_execution(isolatedCwd):
    Path("sgfl.local.json").write_text('{"test":"../outside.luau"}')
    with pytest.raises(SGFLError, match="within"):
        agent_mcp.call("run_test", {})

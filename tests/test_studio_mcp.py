"""A real child and pipes, without a Roblox install or access to a live Studio."""

import os
import sys

import pytest

from sgfl import studio_mcp
from sgfl.studio_mcp import SGFLError, StudioMCP


PROXY = r"""
import json, sys, time

def send(**message):
    print(json.dumps(dict(jsonrpc="2.0", **message)), flush=True)

def read():
    return json.loads(sys.stdin.readline())

init = read()
assert init["method"] == "initialize"
assert init["params"]["clientInfo"]["name"] == "sgfl"
send(id=init["id"], result={"protocolVersion": init["params"]["protocolVersion"]})
assert read()["method"] == "notifications/initialized"

for line in sys.stdin:
    request = json.loads(line)
    assert request["method"] == "tools/call"
    ident = request["id"]
    params = request["params"]
    name = params["name"]
    if name == "list_roblox_studios":
        assert params["arguments"] == {}
        send(method="notifications/tools/list_changed")
        send(id=ident, method="ping")
        assert read() == {"jsonrpc": "2.0", "id": ident, "result": {}}
        text = json.dumps({"studios": [{"id": "a", "file": "island.rbxl"}]})
    elif name == "disconnect":
        break
    elif name == "rpcError":
        send(id=ident, error={"code": -32602, "message": "invalid argument"})
        continue
    elif name == "slow":
        time.sleep(0.2)
        text = "too late"
    else:
        text = params["arguments"]["code"]
    send(id=ident, result={"isError": name == "fail", "content": [{"type": "text", "text": text}]})
"""


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.setattr(studio_mcp, "_command", lambda: [sys.executable, "-u", "-c", PROXY])


def test_stdio_round_trip_and_exit(proxy):
    with StudioMCP() as client:
        assert client.studios() == [{"id": "a", "file": "island.rbxl"}]
        code = 'print("🛩️")\n' + "x" * 100000
        assert client.call("execute_luau", studio_id="a", code=code) == code
    assert client.process.returncode == 0


def test_errors_and_disconnect(proxy):
    with StudioMCP() as client:
        with pytest.raises(SGFLError, match="invalid argument"):
            client.call("rpcError")
        with pytest.raises(SGFLError, match="test failed"):
            client.call("fail", code="test failed")
        with pytest.raises(SGFLError, match="disconnected"):
            client.call("disconnect")


def test_timeout_ignores_late_reply_during_cleanup(proxy):
    with StudioMCP() as client:
        with pytest.raises(SGFLError, match="timed out"):
            client._request("tools/call", {"name": "slow"}, 0.05)
        assert client.call("cleanup", code="done") == "done"


def test_bad_handshake_reaps_proxy(monkeypatch):
    script = "import sys; sys.stdin.readline(); print('bad json', flush=True); sys.stdin.read()"
    monkeypatch.setattr(studio_mcp, "_command", lambda: [sys.executable, "-c", script])
    client = StudioMCP()
    with pytest.raises(SGFLError, match="initialize"):
        with client:
            pytest.fail("Connected despite an invalid handshake")
    assert client.process.returncode == 0


@pytest.mark.parametrize("reply", ["not JSON", "null", "{}", '{"studios":[{}]}', '{"studios":"bad"}'])
def test_malformed_list_is_not_an_empty_inventory(monkeypatch, reply):
    client = StudioMCP()
    monkeypatch.setattr(client, "call", lambda name: reply)
    with pytest.raises(SGFLError, match="invalid Studio list"):
        client.studios()


def test_override_is_a_single_path(monkeypatch, tmp_path):
    path = tmp_path / "Studio MCP.exe"
    monkeypatch.setenv("SGFL_STUDIO_MCP", str(path))
    with pytest.raises(SGFLError, match="not found"):
        studio_mcp._command()
    path.touch()
    assert studio_mcp._command() == [str(path)]


def test_windows_launcher(monkeypatch, tmp_path):
    launcher = tmp_path / "Roblox" / "mcp.bat"
    launcher.parent.mkdir()
    launcher.touch()
    monkeypatch.delenv("SGFL_STUDIO_MCP", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "win32")
    assert studio_mcp._command() == [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(launcher)]

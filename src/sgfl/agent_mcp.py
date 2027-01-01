"""Local stdio MCP adapter, bound to one checkout at startup.

No arbitrary script, output path, environment selection or cloud tools. Calls
share SGFL operations with the CLI, including Studio identity verification.
"""

from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

from . import activity, discovery, headless, local, studio_mcp
from .util import SGFLError, _getInstalledVersion

_VERSIONS = ["2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
_INFO = {"name": "sgfl", "version": _getInstalledVersion() or "dev"}
_GUIDE = ("Call inspect_project first. Leave the shared Rojo server and developer's Studio alone. "
          "For edits, call claim_files, inspect_project with files, then recheck with expect set to "
          "checkout.snapshot before writing. Reconcile overlaps and clear your claim with done=true. "
          "Use run_test for the requested target. For interactive work, pass the studio_id from "
          "start_session to Roblox Studio MCP and close your copy with stop_session using id. "
          "Report changes, test results and unresolved conflicts at handoff. No publishing or Git changes.")
_SELECTOR = {
    "profile": {"type": "string", "description": "Profile from list_test_scenarios. Omit for the default check."},
    "target": {"type": "string", "description": "Exact target ID or alias from list_test_scenarios."},
}


def _tool(name, description, properties=None, required=(), readOnly=False):
    return {
        "name": name, "description": description,
        "inputSchema": {"type": "object", "properties": properties or {},
                        "required": list(required), "additionalProperties": False},
        "annotations": {"readOnlyHint": readOnly},
    }


_TOOLS = {tool["name"]: tool for tool in [
    _tool("inspect_project", "Inspect this shared checkout, Rojo context and tests. Recheck a snapshot before writing.", {
        "files": {"type": "array", "items": {"type": "string"}, "description": "Checkout-relative files you plan to edit."},
        "expect": {"type": "string", "description": "Previous checkout.snapshot for those files. Reject intervening edits."},
    }, readOnly=True),
    _tool("claim_files", "Declare files you plan to edit for an hour or set done to clear your intent. No file locks.", {
        "files": {"type": "array", "items": {"type": "string"}, "description": "Your complete current list of relative paths."},
        "owner": {"type": "string", "description": "Agent label."},
        "done": {"type": "boolean", "description": "Release your own claim."},
    }),
    _tool("list_test_scenarios", "List available checks and their profile, target ID, aliases and execution mode.", readOnly=True),
    _tool("build_local", "Build dist/local.rbxl from this checkout, without publishing.", {
        "failOnWarn": {"type": "boolean", "description": "Reject builds with integrity warnings."},
        "noCache": {"type": "boolean", "description": "Refresh the local build cache."},
    }),
    _tool("run_test", "Run a registered Play check and close the disposable session, including on failure.", {
        **_SELECTOR,
        "allTargets": {"type": "boolean", "description": "Run every target separately. Omit target."},
        "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "description": "Play check timeout in seconds."},
    }),
    _tool("start_session", "Open an isolated local session for interactive Studio MCP inspection.", {
        **_SELECTOR, "play": {"type": "boolean", "description": "Start Play immediately."},
        "owner": {"type": "string", "description": "Short label identifying your task."},
    }),
    _tool("list_sessions", "List this checkout's SGFL sessions and Studio IDs."),
    _tool("stop_session", "Close your verified local session and discard its file.", {
        "id": {"type": "string", "description": "SGFL session ID, not the Studio UUID."},
    }, required=["id"]),
]}


def _validate(name, args):
    if not isinstance(name, str) or name not in _TOOLS or not isinstance(args, dict):
        raise SGFLError("Expected a known SGFL tool and an arguments object.")
    spec = _TOOLS[name]["inputSchema"]
    if set(args) - set(spec["properties"]) or set(spec["required"]) - set(args):
        raise SGFLError(f"Unexpected or missing arguments for {name}.")
    for key, value in args.items():
        prop = spec["properties"][key]
        expected = {"string": str, "boolean": bool, "integer": int, "array": list}[prop["type"]]
        if type(value) is not expected or (expected is str and not value.strip()):
            raise SGFLError(f"Invalid {key} for {name}.")
        if expected is int and not prop["minimum"] <= value <= prop["maximum"]:
            raise SGFLError(f"Out of range {key} for {name}.")
        if expected is list and not all(isinstance(item, str) and item.strip() for item in value):
            raise SGFLError("Expected a list of project files.")


def call(name, args):
    _validate(name, args)
    if name == "claim_files":
        return activity.claim(**args)
    if name in ("stop_session", "list_sessions"):
        root = str(Path.cwd())
        if name == "stop_session" and headless._read(args["id"])["project"] != root:
            raise SGFLError("This session belongs to a different project.")
        with studio_mcp.StudioMCP() as client:
            if name == "stop_session":
                headless.stop(client, args["id"])
                return {"closed": True, "id": args["id"]}
            return {"sessions": [s for s in headless.sessions(client) if s["project"] == root]}

    config = local.readConfig(None)
    if name == "inspect_project":
        return discovery.inspectProject(config, **args)
    if name == "list_test_scenarios":
        return {"tests": discovery.scenarios(config)}
    for mount in config.get("mounts", []):
        discovery.projectFile(mount["file"])
    if "test" in config:
        discovery.projectFile(config["test"])
    if name == "build_local":
        return local.buildLocal(discovery.projectFile("dist/local.rbxl"), config, **args)
    discovery.select(config, args.get("profile"), args.get("target"), allTargets=args.get("allTargets", False))
    with studio_mcp.StudioMCP() as client:
        if name == "run_test":
            return headless.runChecks(client, config, **args)
        return headless.launch(client, config, **args)


def respond(msg):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(None, -32600, "Invalid request")
    if "id" not in msg:
        return None
    ident, method, params = msg["id"], msg["method"], msg.get("params", {})
    if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
        return _error(ident, -32602, "Invalid params")
    protocol = params.get("_meta", {}).get("io.modelcontextprotocol/protocolVersion")
    if protocol and protocol not in _VERSIONS:
        return _error(ident, -32022, "Unsupported protocol version", {"supported": _VERSIONS, "requested": protocol})
    modern = method == "server/discover" or protocol == _VERSIONS[0]
    if method == "initialize":
        requested = params.get("protocolVersion")
        result = {"serverInfo": _INFO, "instructions": _GUIDE, "capabilities": {"tools": {}},
                  "protocolVersion": requested if requested in _VERSIONS[1:] else _VERSIONS[1]}
    elif method == "server/discover":
        result = {"supportedVersions": _VERSIONS, "instructions": _GUIDE, "capabilities": {"tools": {}}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list(_TOOLS.values())}
    elif method == "tools/call":
        try:
            data = call(params.get("name"), params.get("arguments", {}))
        except (SGFLError, OSError, ValueError) as err:
            data = {"error": str(err), "details": getattr(err, "details", None)}
        result = {"content": [{"type": "text", "text": json.dumps(data)}],
                  "structuredContent": data, "isError": "error" in data}
    else:
        return _error(ident, -32601, "Method not found")
    if modern:
        result.update(resultType="complete", _meta={"io.modelcontextprotocol/serverInfo": _INFO})
        if method in ("tools/list", "server/discover"):
            result.update(ttlMs=0, cacheScope="public")
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def _error(ident, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": ident, "error": error}


def serve():
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        for line in sys.stdin:
            try:
                msg = json.loads(line)
            except ValueError:
                response = _error(None, -32700, "Parse error")
            else:
                try:
                    response = respond(msg)
                except Exception as err:
                    response = _error(msg.get("id") if isinstance(msg, dict) else None,
                                      -32603, f"SGFL failed: {type(err).__name__}")
            if response:
                print(json.dumps(response), file=output, flush=True)

"""Small synchronous client for the stdio proxy bundled with Roblox Studio.

Only the proxy belongs to us. Studio hosts, including an idle --headless
launcher, belong to the user and outlive this connection.
"""

import asyncio
import json
import os
from pathlib import Path
from subprocess import DEVNULL, PIPE
import sys

from . import proctree
from .util import SGFLError, _getInstalledVersion


def _command() -> list[str]:
    override = os.environ.get("SGFL_STUDIO_MCP")
    if override:
        path = Path(override).expanduser()
    elif sys.platform == "darwin":
        path = Path("/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP")
    elif sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        path = Path(os.environ["LOCALAPPDATA"]) / "Roblox" / "mcp.bat"
    else:
        raise SGFLError("Set SGFL_STUDIO_MCP to the absolute path of the StudioMCP executable.")
    if not path.is_absolute() or not path.is_file():
        raise SGFLError(
            f"StudioMCP was not found at {path}.",
            suggestions=["Install Roblox Studio or set SGFL_STUDIO_MCP to an absolute file path."],
        )
    if sys.platform == "win32" and path.suffix.lower() in (".bat", ".cmd"):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(path)]
    return [str(path)]


class StudioMCP:
    """One connection per command, with deadlines on both reads and writes."""

    def __enter__(self):
        command = _command()
        self.requestId = 0
        # asyncio supports timed pipe I/O on Windows as well as POSIX.
        self.loop = asyncio.new_event_loop()
        try:
            self.process = self.loop.run_until_complete(
                asyncio.create_subprocess_exec(
                    *command, stdin=PIPE, stdout=PIPE, stderr=DEVNULL,
                    limit=16 * 1024 * 1024, **proctree.popenKwargs(),
                )
            )
        except OSError as exc:
            self.loop.close()
            raise SGFLError(f"Could not start StudioMCP: {exc}") from exc
        try:
            self._request(
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "sgfl", "version": _getInstalledVersion() or "dev"},
                },
                15,
            )
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        try:
            self.process.stdin.close()
            try:
                self.loop.run_until_complete(asyncio.wait_for(self.process.communicate(), 2))
            except asyncio.TimeoutError:
                if self.process.returncode is None:
                    proctree.kill(self.process.pid)
                try:
                    self.loop.run_until_complete(asyncio.wait_for(self.process.wait(), 2))
                except asyncio.TimeoutError as err:
                    if not any(exc):
                        raise SGFLError("StudioMCP proxy did not shut down.") from err
        finally:
            self.loop.close()

    async def _send(self, **message):
        data = json.dumps({"jsonrpc": "2.0", **message}) + "\n"
        self.process.stdin.write(data.encode())
        await self.process.stdin.drain()

    async def _exchange(self, method, params):
        self.requestId += 1
        await self._send(id=self.requestId, method=method, params=params)
        while True:
            line = await self.process.stdout.readline()
            if not line:
                raise SGFLError("StudioMCP disconnected before sending a reply.")
            reply = json.loads(line)
            if not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0":
                raise SGFLError("Malformed StudioMCP response.")
            if "method" in reply:
                if "id" in reply:
                    if reply["method"] == "ping":
                        await self._send(id=reply["id"], result={})
                    else:
                        await self._send(id=reply["id"], error={"code": -32601, "message": "Method not found"})
                continue  # e.g. notifications/tools/list_changed
            if reply.get("id") != self.requestId:
                continue  # late response to an earlier call
            if "error" in reply:
                error = reply["error"]
                message = error.get("message", error) if isinstance(error, dict) else error
                raise SGFLError(f"StudioMCP RPC failed: {message}")
            if not isinstance(reply.get("result"), dict):
                raise SGFLError("StudioMCP response is missing a result.")
            if method == "initialize":
                await self._send(method="notifications/initialized")
            return reply["result"]

    def _request(self, method, params, timeout):
        label = params.get("name", method)
        task = self.loop.create_task(asyncio.wait_for(self._exchange(method, params), timeout))
        try:
            return self.loop.run_until_complete(task)
        except KeyboardInterrupt:
            # Release the stdout reader before a caller's finally block closes a place.
            task.cancel()
            self.loop.run_until_complete(asyncio.gather(task, return_exceptions=True))
            raise
        except asyncio.TimeoutError as exc:
            raise SGFLError(
                f"StudioMCP timed out during {label} after {timeout}s.",
                suggestions=["Check Studio's MCP server is enabled and local socket access is allowed."],
            ) from exc
        except (ValueError, OSError) as exc:
            raise SGFLError(f"StudioMCP communication failed during {label}: {exc}") from exc

    def call(self, name: str, **arguments) -> str:
        timeout = 15 if name == "list_roblox_studios" else 120
        if name == "execute_luau":
            timeout = arguments.get("timeout", 300) + 15
        result = self._request("tools/call", {"name": name, "arguments": arguments}, timeout)
        content = result.get("content")
        if not isinstance(content, list):
            raise SGFLError(f"StudioMCP returned invalid content for {name}.")
        text = "\n".join(
            item["text"] for item in content
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        )
        if result.get("isError"):
            raise SGFLError(f"StudioMCP {name} failed: {text}")
        return text

    def studios(self) -> list[dict]:
        text = self.call("list_roblox_studios")
        try:
            studios = json.loads(text)["studios"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SGFLError("StudioMCP returned an invalid Studio list.", details=text[:500]) from exc
        if not isinstance(studios, list) or not all(
            isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"] for s in studios
        ):
            raise SGFLError("StudioMCP returned an invalid Studio list.")
        return studios

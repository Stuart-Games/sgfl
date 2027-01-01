import signal
import sys

import typer

from .sgfl import (
    start,
    save,
    init,
    inspectCmd,
    claim,
    agents,
    mcp,
    build,
    headless,
    sessions,
    stop,
    test,
    preflightCmd,
    upload,
    publish,
    migrate,
    update,
    ui,
    authLoginCmd,
    authStatusCmd,
    configListCmd,
    configSetCmd,
    configUnsetCmd,
)

# Legacy Windows consoles decode stdout as cp1252, which cannot encode the
# arrow glyphs in interactive prompts; replace rather than crash mid-task
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(errors="replace")

# `sgfl ui` stops a run on Windows with Ctrl+Break (Ctrl+C cannot reach a separate
# console group). Python's default for it ends the process on the spot; treat it
# as Ctrl+C instead so `finally` blocks (Place.rbxl cleanup) still run.
if hasattr(signal, "SIGBREAK"):
    signal.signal(signal.SIGBREAK, signal.default_int_handler)

app = typer.Typer(pretty_exceptions_enable=False)
app.command(help="Build and publish a development place, open Studio and serve Rojo.")(start)
app.command(help="Save the configured place's assets to this checkout.")(save)
app.command(help="Create an SGFL project.")(init)
app.command()(build)
app.command("preflight")(preflightCmd)
app.command()(upload)
app.command(help="Build and publish to the selected environment.")(publish)
app.command()(migrate)
app.command(help="Upgrade SGFL using pipx.")(update)
app.command()(ui)

_TESTING = "Local testing"
_AGENTS = "Agent tools"
app.command(rich_help_panel=_TESTING)(test)
app.command(rich_help_panel=_TESTING)(headless)
app.command(rich_help_panel=_TESTING)(sessions)
app.command(rich_help_panel=_TESTING)(stop)
app.command("inspect", rich_help_panel=_AGENTS)(inspectCmd)
app.command(rich_help_panel=_AGENTS)(claim)
app.command(rich_help_panel=_AGENTS)(agents)
app.command(rich_help_panel=_AGENTS)(mcp)

authApp = typer.Typer(
    pretty_exceptions_enable=False,
    help="Manage per-developer credentials stored at ~/.sgfl/credentials.",
)
authApp.command("login")(authLoginCmd)
authApp.command("status")(authStatusCmd)
app.add_typer(authApp, name="auth")

configApp = typer.Typer(
    pretty_exceptions_enable=False,
    help="Manage per-developer preferences stored at ~/.sgfl/config (not secrets — see sgfl auth for those).",
)
configApp.command("list")(configListCmd)
configApp.command("set")(configSetCmd)
configApp.command("unset")(configUnsetCmd)
app.add_typer(configApp, name="config")

if __name__ == "__main__":
    app()

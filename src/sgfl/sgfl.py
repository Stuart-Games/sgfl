import typer
from contextlib import redirect_stdout
from pathlib import Path
from typing import Annotated, Optional, Callable
from .util import *
from .operations import *


def _runTask(
    taskName: str,
    *,
    detailed: bool,
    pullEnabled: bool,
    envDiagnosticKeys: list[str],
    fn: Callable,
    localOnly: bool = False,
):
    if not localOnly:
        if taskName != "update":
            checkForUpdates()
        # Start and init refresh both guides after pulling or scaffolding.
        if taskName not in ("start", "init"):
            syncClaudeConventions()
    try:
        return fn()
    except typer.BadParameter:
        raise
    except typer.Exit:
        raise
    except SGFLError as err:
        printSgflError(
            err,
            includeEnvDiagnostics=detailed and not localOnly,
            envDiagnosticKeys=envDiagnosticKeys,
            includeDetailedDiagnostics=detailed,
            taskName=taskName,
            pullEnabled=pullEnabled,
        )
        raise typer.Exit(code=1)
    except Exception as err:
        printSgflError(
            SGFLError(
                "Unexpected internal failure.",
                details=str(err),
                suggestions=[
                    "Re-run the command with the same arguments to confirm reproducibility.",
                    "If this keeps happening, report the command and full error text to maintainers.",
                ],
            ),
            includeEnvDiagnostics=detailed and not localOnly,
            envDiagnosticKeys=envDiagnosticKeys,
            includeDetailedDiagnostics=detailed,
            taskName=taskName,
            pullEnabled=pullEnabled,
        )
        raise typer.Exit(code=1)


def _loadEnv(env: Optional[str], envSuffix: Optional[str]) -> None:
    """Layered env load. Order: ~/.sgfl/credentials -> ~/.sgfl/config ->
    .env (or .env.<env>).

    - Credentials file is always tried first (silent if missing) so per-developer
      keys (PUBLISH_KEY/DOWNLOAD_KEY/USER_ID) are available.
    - Config (per-developer preferences, `sgfl config`) loads second with
      override=False, making it the weakest layer: everything above it wins.
    - If `env` is given, .env.<env> is loaded with override=True. The file is
      required (hard fail if missing). `.env` is NOT loaded in this case to
      keep environment isolation explicit.
    - If `env` is None, .env is loaded if present (silent if missing — matches
      legacy behavior).
    - `envSuffix` (deprecated) only applies when no `env` arg is given.
    """
    loadCredentials()
    loadConfig()

    if env:
        loadEnvFile(env)
    else:
        loadBaseEnv()
        if envSuffix:
            setEnvSuffix(envSuffix)


def start(
    env: Annotated[
        Optional[str],
        typer.Argument(
            help="Optional env name. If given, loads .env.<env> instead of .env (e.g. 'testing' loads .env.testing).",
        ),
    ] = None,
    pull: Annotated[
        bool, typer.Option("--pull", "-p", help="Whether to git pull on start.")
    ] = False,
    port: Annotated[
        Optional[int],
        typer.Option(
            "--port",
            help="Port for rojo serve, used exactly as given. Without it, the next free port "
            "upward from the default is picked automatically (with a loud notice) when the "
            "default is taken — e.g. by another sgfl start's rojo serve.",
        ),
    ] = None,
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed .env and API key diagnostics if an error occurs.",
        ),
    ] = False,
    envSuffix: Annotated[
        Optional[str],
        typer.Option(
            "--env-suffix",
            "-e",
            help="[DEPRECATED] Suffix appended to env var names. Prefer the positional <env> arg with .env.<env> files.",
        ),
    ] = None,
):
    if env and envSuffix:
        raise typer.BadParameter(
            "Pass either the positional <env> arg or --env-suffix, not both."
        )
    _loadEnv(env, envSuffix)
    _runTask(
        "start",
        detailed=detailed,
        pullEnabled=pull,
        envDiagnosticKeys=[
            "PLACE_ID",
            "UNIVERSE_ID",
            "PUBLISH_KEY",
            "DOWNLOAD_KEY",
            "EXECUTION_KEY",
            "USER_ID",
        ],
        fn=lambda: startPlace(pull, servePort=port),
    )


def save(
    env: Annotated[
        Optional[str],
        typer.Argument(
            help="Optional env name. If given, loads .env.<env> instead of .env.",
        ),
    ] = None,
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed .env and API key diagnostics if an error occurs.",
        ),
    ] = False,
    envSuffix: Annotated[
        Optional[str],
        typer.Option(
            "--env-suffix",
            "-e",
            help="[DEPRECATED] Suffix appended to env var names. Prefer the positional <env> arg with .env.<env> files.",
        ),
    ] = None,
):
    if env and envSuffix:
        raise typer.BadParameter(
            "Pass either the positional <env> arg or --env-suffix, not both."
        )
    _loadEnv(env, envSuffix)
    _runTask(
        "save",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=["PLACE_ID", "UNIVERSE_ID", "DOWNLOAD_KEY", "EXECUTION_KEY"],
        fn=savePlace,
    )


def migrate(
    env: Annotated[
        Optional[str],
        typer.Argument(
            help="Optional env name. If given, loads .env.<env> instead of .env.",
        ),
    ] = None,
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed .env and API key diagnostics if an error occurs.",
        ),
    ] = False,
):
    """Convert a legacy (.rbxm) project to the new cloud-pipeline format."""
    _loadEnv(env, None)
    _runTask(
        "migrate",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=["PLACE_ID", "UNIVERSE_ID", "DOWNLOAD_KEY", "EXECUTION_KEY"],
        fn=migratePlace,
    )


def init():
    _runTask(
        "init",
        detailed=False,
        pullEnabled=False,
        envDiagnosticKeys=[],
        fn=initPlace,
    )


LocalConfig = Annotated[Optional[Path], typer.Option("--config", help="Local build settings (default sgfl.local.json).")]
CloudArtifact = Annotated[Optional[Path], typer.Option(
    "--cloud", help="Use a copy of an existing cloud-built .rbxl. Makes no cloud requests."
)]
JsonOutput = Annotated[bool, typer.Option("--json", help="Write a JSON result to stdout and progress to stderr.")]
StudioProfile = Annotated[Optional[str], typer.Option("--profile", help="Run a named local Edit preparation before Play.")]
StudioTarget = Annotated[Optional[str], typer.Option("--target", help="Target ID or alias from sgfl inspect.")]


def _localCommand(name, fn, asJson=False, detailed=False):
    def invoke():
        try:
            return fn()
        except (OSError, ValueError) as err:
            raise SGFLError(f"Could not run local {name}.", details=str(err)) from err

    output = sys.stdout
    with redirect_stdout(sys.stderr if asJson else output):
        try:
            result = _runTask(name, detailed=detailed, pullEnabled=False, envDiagnosticKeys=[], fn=invoke, localOnly=True)
        except typer.Exit as exc:
            if asJson:
                err = exc.__context__
                print(json.dumps({"error": str(err), "details": getattr(err, "details", None)}), file=output)
            raise
    if asJson:
        print(json.dumps(result))


def agents(
    codex: Annotated[bool, typer.Option("--codex", help="Register SGFL MCP in this project's .codex/config.toml.")] = False,
):
    """Refresh the SGFL section in AGENTS.md and the project's Claude Code rules."""
    from . import agents as setup, discovery, local

    def run():
        discovery.inspectProject(local.readConfig(None))
        if not setup.syncProjectGuides():
            print("AGENTS.md already current.")
        if codex:
            print("Registered project MCP server." if setup.registerCodex() else "Project MCP already registered.")

    _localCommand("agents", run)


def mcp(
    project: Annotated[Path, typer.Option("--project", file_okay=False, exists=True, resolve_path=True)] = Path("."),
):
    """Serve local-only project tools over MCP stdio."""
    from .agent_mcp import serve
    os.chdir(project)
    serve()


def claim(
    files: Annotated[Optional[list[str]], typer.Argument(help="Checkout-relative paths you intend to edit.")] = None,
    owner: Annotated[Optional[str], typer.Option("--owner", help="Display name for this intent.")] = None,
    done: Annotated[bool, typer.Option("--done", help="Clear only your own edit intent.")] = False,
    asJson: JsonOutput = False,
):
    """Show your planned files to other agents for one hour. Replaces your prior list. Never locks files."""
    from . import activity

    def run():
        result = activity.claim(files or (), owner, done)
        if not asJson:
            if result.get("overlaps"):
                warn("Overlapping claims on " + ", ".join(result["overlaps"]))
            print("Claim cleared." if done else f"Claimed by {result['owner']} for one hour.")
        return result
    _localCommand("claim", run, asJson)


def inspectCmd(
    asJson: JsonOutput = False,
    files: Annotated[Optional[list[str]], typer.Option("--file", help="Check this path for edits. Repeat for more files.")] = None,
    expect: Annotated[Optional[str], typer.Option("--expect", help="Fail if the selected files or checkout changed.")] = None,
):
    """Inspect Git, Rojo, edit claims and runnable tests without launching Studio."""
    from . import discovery, local

    def run():
        report = discovery.inspectProject(local.readConfig(None), files or (), expect)
        if not asJson:
            print(report["project"])
            state = report["checkout"]
            print(f"{state['root']}  {state['branch'] or 'no branch'}  {state['revision'][:12]}")
            if state.get("subject"):
                print(f"Last commit  {state['subject']}")
            if state.get("ahead") is not None:
                fetched = time.strftime("%Y-%m-%d %H:%M", time.localtime(state["fetchHeadTime"])) if state.get("fetchHeadTime") else "unknown"
                print(f"Local {state['upstream']}  {state['ahead']} ahead, {state['behind']} behind. Last fetch activity {fetched}.")
            elif state.get("branch"):
                print("Upstream comparison unavailable." if state.get("upstream") else "No upstream configured.")
            else:
                print("Git status unavailable.")
            print(f"Rojo {state['rojo']['status']} (configured port {state['rojo']['configuredPort']})")
            for listener in state["rojo"]["listeners"]:
                connection = "Studio connected" if listener["studioConnected"] else "Studio connection unknown"
                print(f"  listening on {listener['port']}  cwd {listener['cwd'] or 'unknown'}  {connection}, sync unverified")
            for peer in state["otherCheckouts"]:
                print(f"Other checkout  {peer['root']}  {peer['branch']}  {peer['revision'][:12]}")
            for group in ("staged", "unstaged", "untracked", "conflicts", "claimConflicts"):
                for path in state.get(group, []):
                    print(f"  {group}  {path}")
            for path, people in state["claims"].items():
                print(f"  claimed  {path}  {', '.join(c['owner'] for c in people)}")
            if files:
                if state["overlaps"]:
                    warn("Existing changes in " + ", ".join(state["overlaps"]))
                print(f"Snapshot {state['snapshot']}")
            for entry in report["tests"]:
                print(f"{entry['name']}  {entry['description']}\n  {entry['command']}")
        return report
    _localCommand("inspect", run, asJson)


def build(
    env: Annotated[
        Optional[str], typer.Argument(help="Required for cloud builds. Omit with --local."),
    ] = None,
    out: Annotated[
        Optional[str],
        typer.Option(
            "--out",
            "-o",
            help="Defaults to dist/local.rbxl with --local, dist/place.rbxl for cloud builds.",
        ),
    ] = None,
    local: Annotated[bool, typer.Option("--local", help="Use Rojo and Lune without loading cloud credentials.")] = False,
    config: LocalConfig = None,
    noCache: Annotated[bool, typer.Option("--no-cache", help="Reassemble and refresh the local cache.")] = False,
    asJson: JsonOutput = False,
    noBuild: Annotated[
        bool,
        typer.Option(
            "--no-build",
            help="Skip rojo and reuse the existing Place.rbxl in the project root (it is not deleted afterwards).",
        ),
    ] = False,
    failOnWarn: Annotated[
        bool,
        typer.Option(
            "--fail-on-warn",
            help=(
                "Fail if anything warned that the output may not match the repo "
                "(a blob that did not deserialize, an unwritable sidecar property, "
                "an inferred version). Informational warnings are ignored."
            ),
        ),
    ] = False,
    detailed: Annotated[
        bool,
        typer.Option("--detailed", "-d", help="Print detailed .env and HTTP diagnostics if an error occurs."),
    ] = False,
):
    """Build a place without publishing. Use --local for a disposable development build.

    With ENV, create Saved versions on the configured cloud build place and
    write a release artifact for sgfl upload.
    """
    if local:
        if env or noBuild:
            raise typer.BadParameter("--local cannot be combined with ENV or --no-build.")
        from .local import buildLocal, readConfig

        return _localCommand(
            "build --local",
            lambda: buildLocal(Path(out or "dist/local.rbxl"), readConfig(config),
                               noCache=noCache, failOnWarn=failOnWarn),
            detailed=detailed, asJson=asJson,
        )
    if not env or config is not None or noCache or asJson:
        raise typer.BadParameter("Use sgfl build --local [--config FILE] [--no-cache] or sgfl build ENV.")
    out = out or "dist/place.rbxl"
    loadCredentials()
    loadConfig()
    _runTask(
        "build",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[
            "UNIVERSE_ID",
            "UNIVERSE_ID_BUILD",
            "PUBLISH_KEY",
            "DOWNLOAD_KEY",
            "EXECUTION_KEY",
        ],
        fn=lambda: buildArtifact(env, outPath=out, noBuild=noBuild, failOnWarn=failOnWarn),
    )


def headless(
    play: Annotated[bool, typer.Option("--play", help="Start Play after opening the local copy.")] = False,
    owner: Annotated[Optional[str], typer.Option("--owner", help="Agent name (defaults to SGFL_OWNER or your login).")] = None,
    config: LocalConfig = None,
    profile: StudioProfile = None,
    target: StudioTarget = None,
    cloud: CloudArtifact = None,
    asJson: JsonOutput = False,
):
    """Open an isolated Studio session. Use the returned studio_id with Roblox MCP."""
    from . import discovery
    from .headless import launch
    from .local import readConfig
    from .studio_mcp import StudioMCP

    if cloud and (config or profile):
        raise typer.BadParameter("--cloud opens an existing file and does not apply --config or --profile.")

    def run():
        settings = {} if cloud else readConfig(config)
        discovery.select(settings, profile, target, cloud=cloud)
        with StudioMCP() as client:
            record = launch(client, settings, play=play, owner=owner,
                            cloud=cloud, profile=profile, target=target)
        if not asJson:
            print(f"{record['mode']} session {record['id']}   studio_id {record['studio_id']}")
            print(f"Close with {discovery.command()} stop {record['id']}")
        return record
    _localCommand("headless", run, asJson)


def sessions(asJson: JsonOutput = False):
    """List SGFL sessions for this user across projects."""
    from .headless import sessions as listSessions
    from .studio_mcp import StudioMCP

    def run():
        with StudioMCP() as client:
            records = listSessions(client)
        if not asJson:
            print("ID            MODE          OWNER   MINE   PROFILE   TARGET   HEAD   BUILD   STUDIO_ID   PROJECT")
            for s in records:
                print(f"{s['id']}  {s['mode']:<12}  {s['owner']}  {'yes' if s['mine'] else 'no'}  {s.get('profile') or '-'}  "
                      f"{s.get('target') or '-'}  {s['revision'][:8]}  "
                      f"{s['sha256'][:12]}  {s['studio_id']}  {s['project']}")
        return records
    _localCommand("sessions", run, asJson)


def stop(id: Annotated[str, typer.Argument(help="SGFL session ID from sgfl sessions.")]):
    """Close one verified local SGFL session and discard its copy."""
    from .headless import stop as stopSession
    from .studio_mcp import StudioMCP

    def run():
        with StudioMCP() as client:
            stopSession(client, id)
        print(f"Closed {id}.")
    _localCommand("stop", run)


def test(
    script: Annotated[Optional[Path], typer.Argument(help="Luau check (default project test or Play startup).")] = None,
    config: LocalConfig = None,
    profile: StudioProfile = None,
    target: StudioTarget = None,
    allTargets: Annotated[bool, typer.Option("--all", help="Test each target in this profile in a fresh session.")] = False,
    asJson: JsonOutput = False,
    cloud: CloudArtifact = None,
    clientSide: Annotated[bool, typer.Option("--client", help="Run the check on the Play client.")] = False,
    logs: Annotated[bool, typer.Option("--logs", help="Print Studio console output before closing.")] = False,
    timeout: Annotated[int, typer.Option("--timeout", min=1, max=900, help="Luau timeout in seconds.")] = 30,
):
    """Run a Studio Play check and close the disposable session, including on failure."""
    from . import discovery
    from .headless import runChecks
    from .local import readConfig
    from .studio_mcp import StudioMCP

    def run():
        settings = readConfig(config)
        discovery.select(settings, profile, target, allTargets=allTargets, cloud=cloud)
        with StudioMCP() as client:
            report = runChecks(client, settings, script=script, cloud=cloud, clientSide=clientSide,
                               timeout=timeout, logs=logs, profile=profile, target=target, allTargets=allTargets)
        if not asJson:
            for testResult in report["tests"]:
                print(f"PASS {testResult['result']}")
        return report
    _localCommand("test", run, asJson)


def preflightCmd(
    env: Annotated[
        str,
        typer.Argument(
            help="Env name. Loads .env.<env> on top of ~/.sgfl/credentials.",
        ),
    ],
    detailed: Annotated[
        bool,
        typer.Option("--detailed", "-d", help="Print detailed .env and HTTP diagnostics if an error occurs."),
    ] = False,
):
    """Check every credential is present and still alive, then stop.

    Does no work — no rojo, no execution task, no upload — so it is free to run
    first in CI. An expired key fails here in seconds, named, instead of
    several minutes into a build as "User unauthorized to update place".
    """
    loadCredentials()
    loadConfig()
    _runTask(
        "preflight",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[
            "UNIVERSE_ID",
            "UNIVERSE_ID_BUILD",
            "PUBLISH_KEY",
            "DOWNLOAD_KEY",
            "EXECUTION_KEY",
        ],
        fn=lambda: preflight(env),
    )


def upload(
    artifact: Annotated[
        str,
        typer.Argument(help="Path to a place file produced by sgfl build."),
    ],
    env: Annotated[
        str,
        typer.Argument(
            help="Env name. Loads .env.<env> on top of ~/.sgfl/credentials.",
        ),
    ],
    places: Annotated[
        Optional[str],
        typer.Option(
            "--places",
            help="Comma-separated subset of place names to publish (e.g. 'lobby,arena'). Default: every PLACE_ID_<NAME> in the env file.",
        ),
    ] = None,
    expectPlaces: Annotated[
        Optional[str],
        typer.Option(
            "--expect-places",
            help="Comma-separated place names the caller expects to publish to. Aborts on any mismatch. Required when SGFL_CI is set.",
        ),
    ] = None,
    versionType: Annotated[
        str,
        typer.Option("--version-type", help="Roblox version type. Either 'Published' or 'Saved'."),
    ] = "Published",
    jsonPath: Annotated[
        Optional[str],
        typer.Option("--json", help="Write a machine-readable result (per-place version numbers) to this path."),
    ] = None,
    detailed: Annotated[
        bool,
        typer.Option("--detailed", "-d", help="Print detailed .env and HTTP diagnostics if an error occurs."),
    ] = False,
):
    """Publish an already-built place file to every declared place.

    Uploads only — no rojo, no execution task, no rate limit — so a partial
    failure is safe to re-run with the identical artifact.
    """
    _validateVersionType(versionType)
    loadCredentials()
    loadConfig()
    _runTask(
        "upload",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=["UNIVERSE_ID", "PUBLISH_KEY"],
        fn=lambda: uploadArtifact(
            env,
            artifactPath=artifact,
            placesFilter=_splitNames(places, "--places"),
            versionType=versionType,
            expectPlaces=_splitNames(expectPlaces, "--expect-places"),
            jsonPath=jsonPath,
        ),
    )


def _validateVersionType(versionType: str) -> None:
    if versionType not in ("Published", "Saved"):
        raise typer.BadParameter("--version-type must be either 'Published' or 'Saved'.")


def _splitNames(raw: Optional[str], flagName: str) -> Optional[list[str]]:
    if raw is None:
        return None
    names = [part.strip() for part in raw.split(",") if part.strip()]
    if not names:
        raise typer.BadParameter(f"{flagName} was provided but contained no usable names.")
    return names


def publish(
    env: Annotated[
        str,
        typer.Argument(
            help="Env name. Loads .env.<env> on top of ~/.sgfl/credentials (e.g. 'testing' loads .env.testing).",
        ),
    ],
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed .env and HTTP diagnostics if an error occurs.",
        ),
    ] = False,
    dryRun: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Run the full build (rojo + cloud apply + sidecar patch) and stop before uploading.",
        ),
    ] = False,
    noBuild: Annotated[
        bool,
        typer.Option(
            "--no-build",
            help="Skip rojo and reuse the existing Place.rbxl in the project root (it is not deleted afterwards).",
        ),
    ] = False,
    places: Annotated[
        Optional[str],
        typer.Option(
            "--places",
            help="Comma-separated subset of place names to publish (e.g. 'lobby,arena'). Default: every PLACE_ID_<NAME> in the env file.",
        ),
    ] = None,
    expectPlaces: Annotated[
        Optional[str],
        typer.Option(
            "--expect-places",
            help="Comma-separated place names the caller expects to publish to. Aborts on any mismatch. Required when SGFL_CI is set.",
        ),
    ] = None,
    versionType: Annotated[
        str,
        typer.Option(
            "--version-type",
            help="Roblox version type to publish as. Either 'Published' or 'Saved'.",
        ),
    ] = "Published",
    failOnWarn: Annotated[
        bool,
        typer.Option(
            "--fail-on-warn",
            help=(
                "Fail before uploading if anything warned that the build may not "
                "match the repo. Informational warnings are ignored."
            ),
        ),
    ] = False,
    jsonPath: Annotated[
        Optional[str],
        typer.Option("--json", help="Write a machine-readable result (per-place version numbers) to this path."),
    ] = None,
):
    _validateVersionType(versionType)

    loadCredentials()
    loadConfig()

    _runTask(
        "publish",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[
            "UNIVERSE_ID",
            "UNIVERSE_ID_BUILD",
            "PUBLISH_KEY",
            "DOWNLOAD_KEY",
            "EXECUTION_KEY",
        ],
        fn=lambda: publishPlaces(
            env,
            dryRun=dryRun,
            noBuild=noBuild,
            placesFilter=_splitNames(places, "--places"),
            versionType=versionType,
            expectPlaces=_splitNames(expectPlaces, "--expect-places"),
            jsonPath=jsonPath,
            failOnWarn=failOnWarn,
        ),
    )


def authLoginCmd(
    publishKey: Annotated[
        Optional[str],
        typer.Option(
            "--publish-key",
            help="Set PUBLISH_KEY non-interactively. Combine with the other flags to script setup.",
        ),
    ] = None,
    downloadKey: Annotated[
        Optional[str],
        typer.Option("--download-key", help="Set DOWNLOAD_KEY non-interactively."),
    ] = None,
    executionKey: Annotated[
        Optional[str],
        typer.Option(
            "--execution-key",
            help="Set EXECUTION_KEY (Open Cloud key with the Luau Execution Sessions system) non-interactively.",
        ),
    ] = None,
    userId: Annotated[
        Optional[str],
        typer.Option("--user-id", help="Set USER_ID non-interactively."),
    ] = None,
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed diagnostics if an error occurs.",
        ),
    ] = False,
):
    _runTask(
        "auth-login",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[],
        fn=lambda: authLogin(
            publishKey=publishKey,
            downloadKey=downloadKey,
            executionKey=executionKey,
            userId=userId,
        ),
    )


def update(
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed diagnostics if an error occurs.",
        ),
    ] = False,
):
    _runTask(
        "update",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[],
        fn=runUpdate,
    )


def authStatusCmd(
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed diagnostics if an error occurs.",
        ),
    ] = False,
):
    _runTask(
        "auth-status",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[],
        fn=authStatus,
    )


def configListCmd(
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed diagnostics if an error occurs.",
        ),
    ] = False,
):
    """Show per-developer preferences and whether anything overrides them."""
    _runTask(
        "config-list",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[],
        fn=configList,
    )


def configSetCmd(
    key: Annotated[str, typer.Argument(help="Preference key, e.g. EDITOR_COMMAND.")],
    # Variadic on purpose: `sgfl config set EDITOR_COMMAND zed .` should just
    # work — the words are joined with spaces, so multi-word commands need no
    # quoting and there is no "Got unexpected extra argument" dead end.
    value: Annotated[
        list[str],
        typer.Argument(
            help="Value to store; multiple words are joined, so no quoting needed. "
            "For EDITOR_COMMAND: a shell command (zed .), or 'none' to disable the editor launch."
        ),
    ],
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed diagnostics if an error occurs.",
        ),
    ] = False,
):
    _runTask(
        "config-set",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[],
        fn=lambda: configSet(key, " ".join(value)),
    )


def configUnsetCmd(
    key: Annotated[str, typer.Argument(help="Preference key to remove, e.g. EDITOR_COMMAND.")],
    detailed: Annotated[
        bool,
        typer.Option(
            "--detailed",
            "-d",
            help="Print detailed diagnostics if an error occurs.",
        ),
    ] = False,
):
    _runTask(
        "config-unset",
        detailed=detailed,
        pullEnabled=False,
        envDiagnosticKeys=[],
        fn=lambda: configUnset(key),
    )


def ui(
    folders: Annotated[
        Optional[list[str]],
        typer.Argument(help="Extra folders to scan for projects, for this run only. Saved folders come from ~/.sgfl/ui.json."),
    ] = None,
    port: Annotated[int, typer.Option("--port", help="Dashboard port.")] = 8765,
    openBrowser: Annotated[
        bool, typer.Option("--open/--no-open", help="Open the dashboard in your browser on launch.")
    ] = True,
):
    """Localhost dashboard: finds your sgfl projects, keeps rojo serve alive, runs Start and Save."""
    from .dashboard import runDashboard

    runDashboard(folders or [], port, openBrowser)

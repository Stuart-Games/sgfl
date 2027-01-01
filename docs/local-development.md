# Local builds and headless Studio

Use SGFL 2.16 or later. Run commands from the game checkout containing `default.project.json` and `assets.json`. Keep the checkout as the source of truth.

## Choose the shortest workflow

| Goal | Command |
| --- | --- |
| Open a file manually | `sgfl build --local` and open `dist/local.rbxl` |
| Run the project's Play check and exit | `sgfl test` |
| Discover tests and runnable commands | `sgfl inspect --json` |
| Test one configured target | `sgfl test --profile shop --target Compass --json` |
| Inspect a new Edit session through Studio MCP | `sgfl headless --owner terrain --json` |
| Start a playtest and keep it open | `sgfl headless --play --owner physics --json` |
| Test a previously assembled cloud artifact | `sgfl headless --cloud dist/place.rbxl --play` |
| Look up session IDs and build hashes | `sgfl sessions --json` |
| Discard one session | `sgfl stop <id>` |

**Local commands never publish, create Roblox versions, or join Team Create.** They skip SGFL credentials, environment files, update checks, editor launch and Rojo serving. Play still runs the game's code and Studio may request assets. Use trusted checkouts.

Use `sgfl build <env>` for release artifacts. It creates Saved versions on the configured build place. `sgfl start` also publishes. Keep local outputs separate from any upload workflow. The `--cloud FILE` option on `headless` and `test` takes an existing binary place and copies it unchanged. SGFL cannot verify how that file was built.

## Prerequisites

- Install the project's tools with Rokit and fetch Git LFS files. Local assembly was tested with Rojo 7.7.0 and Lune 0.11.2. Projects using Wally retain SGFL's usual dependency sync, which may require network access.
- Studio automation needs a signed-in build that supports headless sessions and the [Studio MCP server](https://create.roblox.com/docs/studio/mcp) enabled. SGFL runs the bundled StudioMCP proxy. Set `SGFL_STUDIO_MCP` to its absolute path for a custom installation.
- SGFL reuses an empty headless launcher. If none is available, it can start a reusable `--headless` host on macOS or with `SGFL_STUDIO` set to the absolute Studio executable. On Windows you can also start that host yourself. An empty host may remain for subsequent tests. A build-only runner needs neither Studio nor MCP.

### How Lune is updated

Lune runs Luau outside Studio. SGFL uses it to deserialize the Rojo place, apply projected entries and run the project hook. The game can also run standalone Luau tests and model preparation scripts with Lune. Engine behaviour such as rendering and client replication still needs Studio.

SGFL pins [Lune 0.11.2](https://github.com/lune-org/lune/releases/tag/v0.11.2). On a cache miss it checks for the exact executable in SGFL's tools directory, Rokit storage or a standalone installation. If absent, it downloads the pinned official archive over HTTPS, verifies the archive and executable SHA-256 values bundled in SGFL, and installs a private copy. A mismatched managed binary fails verification. SGFL checks the executable before each use. Set `SGFL_OFFLINE=1` to disable this download. Preinstall the exact version with Rokit on offline build workers.

Updating SGFL advances this pin when the new serializer has been tested. A new upstream release alone never changes the executable. SGFL leaves project manifests, global tools and unrelated dependencies alone. The verifier covers Lune only. Use a trusted SGFL installation, project and Rojo toolchain.

## Agent discovery and MCP

`sgfl init` and `sgfl start` automatically create or refresh the SGFL section in `AGENTS.md`. Start runs this step after any requested pull. It reports changes without prompting and leaves current files alone. Keep project-specific text outside the `<!-- sgfl:begin -->` and `<!-- sgfl:end -->` markers. Ambiguous markers or merge conflicts trigger a warning and leave the file alone. Commit the guide with the game to make it available on fresh clones.

SGFL also refreshes its gitignored `.claude/rules/sgfl-conventions.md` so Claude Code receives the workflow even when [Claude Code gives CLAUDE.md priority](https://code.claude.com/docs/en/memory#when-claude-code-reads-agents-md). Existing `CLAUDE.md` files are preserved. Use `sgfl agents` to update both guides without starting Studio or publishing. MCP registration stays separate. Inspection, local builds and tests leave instruction files unchanged.

For shell agents and CI, run the exact command from `tests[].command`. JSON output goes to stdout with progress on stderr. A successful `sgfl test --json` returns `passed` and a `tests` array with each target, its client or server result, revision and build hash. Check the exit code. A failed test exits nonzero. Use `--logs` for the Studio console.

For clients that discover MCP tools, SGFL exposes the same operations over stdio. In a trusted game checkout, run `sgfl agents --codex` to register it in the project's `.codex/config.toml`. This is an explicit opt-in and will not replace an existing SGFL server. The generated command and project paths are machine-specific. Keep that configuration local. Reload the client and check `codex mcp get sgfl --json` from the project. [Codex only loads project settings for trusted projects](https://developers.openai.com/codex/mcp/). SGFL never sets trust or changes the user-wide config.

For another MCP client, set the stdio command to the installed SGFL executable and pass arguments `["mcp", "--project", "/absolute/path/to/checkout"]`. Allow time for a Play session to load and close. SGFL sets a 480-second Codex tool timeout. For large target lists use one call per target.

| Tool | Purpose |
| --- | --- |
| `inspect_project`, `list_test_scenarios` | Inspect checkout state and discover checks and aliases |
| `claim_files` | Declare intended files or clear your claim with `done` |
| `run_test` | Pass a registered `profile` and `target` or set `allTargets` to true |
| `build_local` | Assemble the local snapshot |
| `start_session`, `list_sessions`, `stop_session` | Manage verified local copies for this project |

The SGFL server offers no cloud actions, arbitrary script argument or arbitrary output path. Registered tests and Edit preparations execute project code, so review them before running a checkout. Use Roblox Studio MCP separately for interactive actions such as screenshots.

## Agent workflow

Share one checkout and leave the developer's Rojo server and Studio window alone. Each agent builds a separate disposable copy from disk, including everyone's current changes. Run one combined test and review at handoff. Leave publishing and shared Git operations to the developer unless explicitly requested.

1. **Inspect.** Use `sgfl inspect --json` or MCP `inspect_project`. Check the path, branch, last commit and staged, unstaged and untracked files. Other checkouts include nearby SGFL clones and Rojo directories with matching origins. Upstream counts use the local tracking ref. The fetch time is the last change to FETCH_HEAD for any ref. Inspection never fetches or verifies the remote.
2. **Edit.** Signal your complete list of intended files with `sgfl claim --owner physics src/Body.luau`. Claims expire after an hour or on `sgfl claim --done`. They indicate intent only. Check `sgfl inspect --file src/Body.luau --json` for overlapping changes and claims, then repeat with `--expect` and the returned `checkout.snapshot` before writing. Repeat `--file` for multiple paths. MCP uses `files` and `expect`. A mismatch means re-read and reconcile. Use contextual edits and preserve unclaimed changes too. These checks do not lock external editors.
3. **Test.** Use the listed command, or launch an interactive session. Use **`studio_id`** with Roblox Studio MCP and the shorter **`id`** with `sgfl stop`. Rebuild after source edits. The SHA-256 identifies the initial place before Studio edits. Each launch gets its own writable file even on a cache hit.

On systems with `lsof`, inspection pairs the Rojo listener's working directory and port with an established Studio socket. A command with an explicit project path can serve files outside its working directory. A connection does not prove which changes have synced. Verify the relevant source in Studio when needed. No automatic switching, serving or reconnecting occurs during inspection or local tests.

`sgfl sessions` marks your copies with `mine`. Session ownership uses the client thread or terminal identity, falling back to the parent process. For clients sharing an identity or changing processes, set a distinct stable `SGFL_AGENT_ID` per agent. The visible `--owner` label is separate. These are cooperative safeguards for one OS account. SGFL checks the session ID, file and headless state before closing. Copies without a matching creator stay untouched. Only your own disconnected copies older than 24 hours can be cleaned up during discovery, when Studio reports peers, no session reports that file and there is no lock.

## Try the sample project

The [shop example](../examples/local) contains a complete local project with a small catalog. From the SGFL repository, run the following commands after installing the prerequisites.

```sh
cd examples/local
rokit install
sgfl inspect --json
sgfl build --local --fail-on-warn
sgfl test
sgfl test --profile shop --all
```

The [server check](../examples/local/checks/smoke.luau) verifies that the assembled catalog has prices. The [client check](../examples/local/checks/price.luau) checks the price of each replicated item in a separate Play session. To run a single case, use `sgfl test --profile shop --target Compass`.

## Project settings

An optional `sgfl.local.json` in the game root can supply local-only models and a test. `--config FILE` selects a different settings file. All paths in the settings are relative to the game root.

```json
{
  "mounts": [
    {"parent": "ServerStorage", "file": "fixtures/TestMap.rbxm"}
  ],
  "test": "checks/smoke.luau"
}
```

SGFL inserts all roots of each model under its dotted parent after entry restoration and before `postapply.luau`. Nested parents must exist. Duplicate names fail the build. Cloud assembly ignores this file. Omit `mounts` if the model already comes from Rojo or the saved project.

`sgfl test [check.luau]` runs the specified script or configured check in Play on the server. Pass `--client` for a client check, `--timeout 60` for a longer Luau timeout (default 30 seconds), or `--logs` to print the Studio console before closing. Wait for game-specific readiness inside the check. Raise an error, fail an assertion or return false to fail the command. A string return value supplies a success message. Output logs alone do not determine success. Without a script SGFL checks only that local Play started.

### Optional Studio profiles

Add a `profiles` section to `sgfl.local.json`. A profile can define an optional Edit preparation and a client or server check. Preparation has a separate 180-second timeout. Profiles cannot be combined with `--cloud`.

```json
{
  "profiles": {
    "buoyancy": {
      "description": "Check that the selected hull floats at its expected waterline.",
      "targets": ["Tug", "Ferry"],
      "serverTest": "checks/buoyancy.luau"
    }
  }
}
```

Use `sgfl test --profile buoyancy --target Tug` or `sgfl test --profile buoyancy --all`. Each target gets a fresh session. The batch stops at the first failure. Use `clientTest` for client checks and `prepare` for a Luau file to run in Edit. All three script types receive `sgfl.target` with the canonical ID. Target IDs use letters, digits, underscores, dots or hyphens and start with a letter or digit. Profiles without targets work as before.

For discovery from source, replace the list with `"targets": {"directory": "src/Ships", "requires": "Hull.luau"}`. SGFL lists each child directory that contains that file. Optional `aliases` map short names to IDs. Set `defaultTarget` for a deliberate fallback when no target is supplied. An unknown target always fails. The project check should verify that the runtime actually loaded the selected model.

### Editable meshes and images

Set `"editableAssets": true` in a profile with a `prepare` script to expose the shared SGFL helper in Edit. The project chooses which assets to stage and where its Play code reads them. For example, a mesh preparation can run the following in a disposable session.

```lua
local part = game:GetService("ReplicatedStorage").Ships[sgfl.target].Hull
sgfl.assets.collect("mesh", part.MeshContent)
return sgfl.assets.install()
```

Collect images with `sgfl.assets.collect("image", appearance.ColorMapContent)`. Install once after collecting. Studio reads authorised numeric Roblox asset URIs, deduplicates them per session and stages compressed geometry and pixels in the disposable place. The mesh format carries positions, normals and UVs with up to 65,535 IDs per channel. It does not transfer authored bone weights or vertex colours. The Play adapter can use `require(game.ReplicatedStorage.SGFLEditableAssets).mesh(content)` or `.image(uri)`. The helper does not rewrite any project scripts on its own.

Staged assets do not validate live Roblox permissions or performance. Use `sgfl headless --profile buoyancy --target Tug --play` to keep a prepared copy open. A positional script overrides the profile check. Add `--client` for a replacement client script.

## Build fidelity and cache

SGFL uses the same normalized asset entries, include and exclude filters, Rojo mount protection, references, hook and binary sidecar data as the release pipeline. Lune supplies a local DataModel. Engine-only hooks may fail, and newer properties or binary types can be unavailable. Review warnings. `sgfl build --local --fail-on-warn` makes them fatal even on a cache hit.

SGFL caches one assembled place per checkout under `~/.sgfl/local` (override with `SGFL_LOCAL_DIR`). Each build uses a temporary directory and a per-checkout lock. For ordinary Rokit-pinned mounts, SGFL hashes source contents including nested projects, metadata and untracked files before starting either tool. For other layouts it checks the compiled Rojo output. Both paths include SGFL entry bytes, local models, the hook and the assembler. Cache hits verify the output digest and replay warnings. Use `--no-cache` to force reassembly, or `--out path.rbxl` to change the local output. A failed build leaves the previous output in place.

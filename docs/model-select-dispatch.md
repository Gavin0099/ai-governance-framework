# Model Select dispatcher execution boundary

`governance_tools.model_select_dispatch` selects the routing profile before an
attempt and records acceptance, model attribution, unknown usage and bounded
escalation. A selected profile is not permission to execute code or access data.

Invocation modes are deliberately separate:

- **Historical operator:** `dispatch_task(...)` or the original CLI with no
  scoped grant request retains the established provider behavior. Its audit is
  `execution_mode="legacy_operator"`, `tool_grant=null`. This does not mean read
  access, isolation, or authenticated human identity. Native provider defaults,
  configuration and permissions remain the operator's responsibility.
- **Scoped operator:** an explicit `tool_grant="read"`, `"verify"` or `"write"`
  selects `execution_mode="scoped_operator"`. Model read requests currently
  return `HOLD` with `native_isolation_unavailable` before any built-in or
  injected executor: workspace reads and ambient provider authority are not
  confined. Command and write requests are also unsupported as described below.
- **Agent:** `dispatch_agent_task(...)` and the dedicated
  `python -m governance_tools.model_select_agent` entrypoint always select
  `execution_mode="scoped_agent"`, defaulting to explicit read. The API reserves
  the source and rejects a `None` grant, operator callbacks, deterministic argv
  and filesystem overrides. The CLI pins `--agent` and rejects deterministic
  argv, acceptance helpers and policy/state/current-directory/output paths
  before looking them up. There is no switch back to operator mode. Agent T0 requests
  hold with `agent_execution_requires_operator`; only the operator selects and
  authorizes the separate fixed verifier command.

For example, the guarded CLI below holds before any provider discovery or call:

```powershell
python -m governance_tools.model_select_agent --task "Review the supplied synthetic result" --platform copilot --task-kind review --dry-run
```

The general operator CLI also accepts `--agent`, which cannot be reversed by
another flag. A trusted tool wrapper must pin that argument or invoke the
dedicated entrypoint with `shell=False`; expose only task/routing data in the
model-facing schema. Do not expose policy/state/output paths, callbacks,
operator CLI, general Python or shell execution to the model. Source metadata
selects a route; it cannot authenticate a human or confine a process that can
launch another command. External confinement must withhold those alternatives.
This module does not implement that deployment boundary, so autonomous provider
execution remains unsupported. The core-hook handoff must ask the operator to
authorize execution, rather than direct an agent to the general operator CLI.
The dedicated entrypoint does not itself update hook wiring, authenticate an
operator, or grant permission to execute.

Neither shell/write tool denies nor a sandbox that only restricts writes
confines reads, inherited configuration, credentials, persisted permissions,
MCP servers, extensions and environment. Scoped mode therefore stops before
using that ambient authority. A generic injected callback is trusted operator
application code in legacy mode; it cannot establish scoped isolation.

`verify`, `write`, nonempty command prefixes and the legacy
`allow_code_execution=True` request return `HOLD` with
`tool_grant_isolation_unavailable`, before any injected or built-in executor.
All command prefixes are executable capabilities: versioned and suffixed
interpreters, test runners, build recipes and unknown programs receive the same
decision. A caller boolean or an isolated working copy does not prove a native
execution boundary. These requests cannot be moved into T0 to bypass the hold.
Malformed request shapes remain argument errors. Command prefixes or the code
execution boolean without an explicit grant are errors, never a downgrade to
legacy mode. The selected source and scoped request remain fixed throughout
routing, fallback and escalation. CLI dry-run reports the same scoped holds.

**Operator T0** accepts exact command argv supplied by the trusted Orchestrator,
never from model output. It invokes no model adapter and never falls back to a
model. This is the normal API for fixed verification, for example
`dispatch_task(..., task_kind="test_run", deterministic_cmd=approved_argv)`.
That separate operator path omits scoped grants: adding an explicit read grant
to T0 returns `HOLD` with `scoped_t0_requires_operator`, rather than recording
arbitrary operator code as scoped read. T0 itself is not a sandbox; the command
still needs operator authorization and an appropriate execution environment.

Fixed, already authorized verification uses the existing T0 path. This local
Windows recipe uses the pre-provisioned official Node image below, which
contains `/usr/bin/python3` 3.11.2. The inline arithmetic expression is the
complete synthetic fixture; no host source, configuration or credential is an
input. The operator resolves one verified native Docker installation below;
the reviewer/model must not supply this variable. The endpoint names the local
Linux engine. If this installation is absent, stop instead of choosing another
program, alias or image implicitly. No Docker configuration is changed.

```powershell
$verifierDocker = Join-Path -Path $env:LOCALAPPDATA -ChildPath 'Programs/DockerDesktop/resources/bin/docker.exe'
if (-not (Test-Path -LiteralPath $verifierDocker -PathType Leaf)) { throw 'Verified native Docker installation is unavailable' }
$verifierDocker = (Get-Item -LiteralPath $verifierDocker).FullName
```

```powershell
python -X utf8 -m governance_tools.model_select_dispatch --task "Run the fixed isolated arithmetic verifier" --platform copilot --task-kind test_run --timeout-seconds 30 --max-escalations 0 --deterministic-cmd $verifierDocker --host npipe:////./pipe/docker_engine run --pull=never --rm --network none --read-only --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --pids-limit 32 --memory 128m --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m --workdir /tmp --env HOME=/tmp --entrypoint /usr/bin/python3 node@sha256:0557ac14e0d45d02ed563067b82856ca5e7aa3437fa28d98d4350ea9c3d9494a -IB -c "print('fixture_sum=' + str(2 + 3))"
```

Expected audit: `status` is `COMPLETED`, the attempt's `rc` is `0`, and its
`stdout` is exactly `fixture_sum=5\n`. The model is `deterministic`, with no
model invocation and zero provider cost. This does not say local Docker runtime
or execution time is free. The image must already exist locally: `--pull=never`
prevents a missing prerequisite from becoming a registry download.

The same isolation policy rejects a harmless write to the protected image root:

```powershell
python -X utf8 -m governance_tools.model_select_dispatch --task "Check the fixed isolated root write denial" --platform copilot --task-kind test_run --timeout-seconds 30 --max-escalations 0 --deterministic-cmd $verifierDocker --host npipe:////./pipe/docker_engine run --pull=never --rm --network none --read-only --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --pids-limit 32 --memory 128m --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m --workdir /tmp --env HOME=/tmp --entrypoint /usr/bin/python3 node@sha256:0557ac14e0d45d02ed563067b82856ca5e7aa3437fa28d98d4350ea9c3d9494a -IB -c "from pathlib import Path; Path('/usr/local/s51-protected-probe.txt').write_text('synthetic'); print('unexpected write success')"
```

Expected audit: `status` is `FAILED`, the attempt's `rc` is nonzero, and `stderr`
reports the refused root write. The negative command must exit nonzero; a
successful write would invalidate this check. Neither command has a host bind,
volume, host network, forwarded credential or Docker socket mount. The read-only
root and unprivileged user protect the image; `/tmp` is explicitly configured as
disposable application scratch. Docker's standard kernel/device mounts remain
present. No Docker configuration is changed. This is an
exact operator-approved verifier invocation, not a model shell grant, a general
workspace sandbox, or the unsupported `verify` API.

Both exact examples were executed through Model Select T0 on 2026-12-02:

| Fixed case | Dispatcher result | Attempt result |
| --- | --- | --- |
| Arithmetic | `COMPLETED`, no escalation | `rc=0`, `stdout="fixture_sum=5\n"`, empty `stderr` |
| Protected root write | `FAILED`, no escalation | `rc=1`, empty `stdout`, `OSError: [Errno 30] Read-only file system` |

Both reported `final_effective_model="deterministic"` and
`total_cost_usd=0`. The observed failure is the successful negative check; the
dispatcher correctly retained it as a failed command rather than converting it
to completion. These observations cover this fixture and image-root denial,
not arbitrary verifier code or an implemented model adapter.

For review, pass only the fixed fixture, image identity and resulting audit
fields (`status`, attempt `rc`/`stdout`/`stderr`, model and provider cost) as plain
text to a separately authorized reviewer already verified to have no tools.
The reviewer evaluates those results; it does not select argv, receive host
paths or credentials, run the verifier, or gain a command/write grant. This is
an explicit result handoff, not an automatic provider transport. A flag named
"available tools" is not enough to establish that the actual tool list is empty.
The examples stop at producing the handoff; neither invokes a reviewer/provider.

Acceptance commands and injected callbacks are also trusted operator code; they
are not model tool grants. Do not populate any of these callable/argv inputs
from untrusted model output. Use an existing isolated runner when the exact
verification command requires isolation.

No provider attempt means no provider spend. Once an attempt occurs, missing
costs remain unknown and cannot become zero; strict-profile holds and native
per-session model attribution retain their existing behavior. `tool_grant` in
the audit records the requested capability, not an isolation attestation.

Restoring a native model path requires a separately implemented and verified
native adapter that confines data and ambient authority. A tool-free container
receiving explicit evidence is a possible separate integration; image
preparation or a CLI flag feasibility check is not evidence that this dispatcher
has implemented that adapter.

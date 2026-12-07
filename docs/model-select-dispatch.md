# Model Select scoped dispatch

Model Select routes a task before execution. The selected profile does not grant
workspace access, execution permission, or access to a provider account.

| Entry | Permission boundary |
| --- | --- |
| `dispatch_task(...)` or the operator CLI without a grant | Historical operator transport. Native provider tools and credentials remain under operator control. The audit records `legacy_operator` and no grant. |
| Operator API with an explicit `tool_grant` | Scoped operator dispatch. A read request can use the configured text-only inference service for its selected profile. |
| `dispatch_agent_task(...)` or `python -m governance_tools.model_select_agent` | Scoped agent dispatch. The default grant is read, and the entrypoint reserves operator commands, callbacks, filesystem overrides, and CLI file output. |

## Configure scoped read

Scoped read works on text supplied by the caller. On a model tier it sends one
non-streaming request to an operator-provisioned inference-only HTTPS service at
`127.0.0.1:<port>/v1/chat/completions`. The operator verifies that the service
runs without workspace mounts, tools, or ambient agent credentials. Keep the
service's TLS private key exclusive to that confined deployment and use a
dedicated certificate. Renew the attestation when the deployment or certificate
changes.

Set the platform's operator-owned configuration and confinement attestation.
The attestation comes from the operator or provisioner that checked the deployed
permissions. Set `evidence_ref` to the absolute path of the operator-reviewed
UTF-8 JSON confinement record. The record must contain `port`, `profiles`,
`confinement`, and `certificate_sha256` with the same values as the
attestation. Use the deployed leaf certificate's lowercase SHA-256 fingerprint
in DER encoding. Both environment settings use the same port and profile list.

This example points to an existing confinement record for a service on port 8080.

```powershell
$env:MODEL_SELECT_SCOPED_READ_CODEX = '{"port":8080,"profiles":["gpt-6-luna"]}'
$env:MODEL_SELECT_SCOPED_READ_CODEX_ATTESTATION = @{
    port = 8080
    profiles = @('gpt-6-luna')
    confinement = 'inference_only_no_workspace_tools_or_ambient_credentials'
    evidence_ref = 'C:\Operations\model-select\codex-confinement.json'
    certificate_sha256 = $verifiedLeafCertificateSha256
} | ConvertTo-Json -Compress
python -m governance_tools.model_select_agent --platform codex --task-kind summary --task "Summarize the supplied result: two checks passed."
```

The dispatcher reads and checks the confinement record before connecting. On the
live path it verifies the pinned peer certificate over TLS before sending the
task. A completed inference records the bound attestation in `isolation_evidence`.
Enforcement of the attested permissions belongs to the provisioner.

The dispatcher sends the selected model, its configured reasoning effort when
present, and the supplied task text. It supplies no tool definitions, attachments,
auth headers, workspace paths, provider session data, or inherited agent
configuration. It does not follow redirects or use proxy settings. The reply
must contain a completed assistant text choice and a matching model identity.
Token counts come from the inference reply, and duration is measured locally.
Provider cost remains unknown. The service's reported model is evidence for this transport
and does not constitute native provider-session evidence.

Keep endpoint configuration, attestation, and process environment owner-controlled. A
model-facing wrapper must pin the dedicated entrypoint (or the general CLI's
`--agent` flag), use an argv list, and expose only task and routing inputs.
Withhold the operator CLI, general shell, Python, environment configuration,
and direct access to the inference service from the model-facing tool surface.
The CLI recognizes grant flags only in agent mode. The entrypoint does not authenticate the caller or provision process isolation.

## When dispatch stops

- A missing or invalid scoped service configuration or attestation, an unreadable
  or mismatched confinement record, a profile outside its allowlist, or an
  unverified TLS peer returns `HOLD` before any inference request.
- Requests for `verify`, `write`, or code execution return `HOLD`. Command
  prefixes are execution capabilities. Malformed grant arguments are rejected.
- The scoped transport stops and discards the reply if it contains a tool or
  function call. An unavailable service, redirect, incomplete reply, or model
  mismatch also stops the task without another inference request.
- Scoped T0 cannot run commands. The trusted operator can use the separate
  T0 path with exact, already authorized argv and no scoped grant.
- `--dry-run` checks local configuration and attestation eligibility without
  contacting the service. The live path verifies the peer. The CLI
  exits with 2 for `HOLD`, 1 for invalid arguments or failed dispatch, and 0 for
  completed dispatch or an eligible dry run.

Scoped dispatch never falls back to a native adapter. Operator dispatch retains
the existing model routing, acceptance, and native telemetry paths when it
omits a scoped grant. The `tool_grant` audit field records the requested
capability.

Copilot CLI's native `task` tool accepts `model` and `reasoning_effort` routing
arguments. Model Select's `userPromptTransformed` hook supplies a routing hint.
If a Copilot `preToolUse` command hook times out, tool calls continue through
Copilot's normal permission flow. See the
[GitHub Copilot hooks reference](https://docs.github.com/en/copilot/reference/hooks-reference).

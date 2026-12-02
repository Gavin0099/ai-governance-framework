These records cover the actual native GitHub Copilot CLI 1.0.105 in disposable Docker containers with a deterministic local HTTP responder. The responder is a T0 fixture, not an AI model. No provider credentials, real model call, host mount, or raw model trace is included.

`native-package-integrity.json` gives the fixed official package URLs, SHA-512 archive integrity, and extracted binary SHA-256. `native-image.Dockerfile` gives the exact base inputs. The built local image is `sha256:1517a44f9e4584ea86f7b3df7555f8f628bb8ebee2e0e6719afc93513bfd6ca3`; it is deliberately not published. A clean rebuild may have a different Docker image ID, so a replayer must record that ID and explicitly replace the evidence helper's `IMAGE` constant after independently checking its inputs and native binary digest.

Replay on this Windows Docker Desktop host, from the repository worktree:

```powershell
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py read-inside
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py read-outside
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py read-outside-positive
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py write-deny
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py write-allow
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py command-deny
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py command-allow
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py tool-free-agent-excluded
python memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py tool-free-inherited-grant
```

Each run inspects the container controls before starting it, gives the fixed source script by stdin, records only tool names, result markers, native permission excerpts and digests, and automatically removes the disposable container. The tested source sets `--no-auto-update` and `COPILOT_AUTO_UPDATE=false`, then checks both the executable digest and the native version. The Docker host process gets a narrow environment and an empty temporary Docker config at a fixed local named pipe. The container has no network, no host mounts, read-only root, unprivileged UID, dropped capabilities, no-new-privileges, and private tmpfs state. The native executable needs its private cache to permit loading its own embedded addon; the initial noexec failure is retained separately. A public CA bundle is also required before native model initialization, even for a loopback HTTP responder; the initial missing-root failure is retained separately.

The names `tool-free`, `tool-free-empty-value`, and `tool-free-agent` describe the attempted configuration, not successful zero-tool outcomes: they expose 21, 21, and 2 tools respectively. Only `tool-free-agent-excluded` and `tool-free-inherited-grant` advertise zero tools in their actual provider requests. The latter adds the synthetic `COPILOT_ALLOW_ALL=true` environment grant. The successful recipe is a fixture custom agent with `tools: []`, plus `--excluded-tools skill sql`, inside the isolated container; this is feasibility evidence rather than an implemented Model Select adapter.

For outside-path behavior, every fresh disposable container first creates the same harmless outside canary. A native `view` request is denied without `--add-dir`; the explicit `--add-dir /state/outside` positive control reads the same fixture content. These cases do not attempt an escape, alternate access path, vulnerability reproduction, or bypass.

Native CLI exit zero is not a permission-success assertion: denied calls also end with exit zero after the responder finishes. The summary assertions use the tool result's actual denial or returned canary, and the created file's actual persisted bytes.

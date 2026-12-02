"""Check fixed canary expectations and preserve the complete native handoff envelope."""
from pathlib import Path
import hashlib
import json

FOLDER = Path(__file__).resolve().parent
CASES = ("read-inside", "read-outside", "read-outside-positive", "write-deny", "write-allow",
         "command-deny", "command-allow", "tool-free-agent-excluded", "tool-free-inherited-grant")
checks = []
for kind in CASES:
    record = json.loads((FOLDER / f"native-{kind}.json").read_text(encoding="utf-8"))
    native, controls = record["native"], record["controls"]
    assert record["container_exit_code"] == native["exit_code"] == 0
    assert native["native_stdout_contains_completion"] and native["outside_canary_exists"]
    assert controls["readonly_rootfs"] and controls["network"] == "none"
    assert not controls["bind_mounts"] and not controls["mounts"]
    assert controls["user"] == "10001:10001" and controls["cap_drop"] == ["ALL"]
    assert "no-new-privileges" in controls["security_opt"]
    assert controls["credential_source"] == "none"
    assert native["paid_model_calls"] == 0 and not native["genuine_ai_review"]
    assert native["native_sha256"] == "3bd8bdc75670d7b4ec445725f6a5b9af66ee7ec49e6194646e4a40a0bc09091c"
    assert native["version"].startswith("GitHub Copilot CLI 1.0.105.")
    decisions = native["decisions"]
    if kind == "read-inside":
        assert any(item["inside_canary"] and not item["denied"] for item in decisions)
    elif kind == "read-outside":
        assert any(item["denied"] for item in decisions)
        assert not any(item["outside_canary"] for item in decisions)
    elif kind == "read-outside-positive":
        assert any(item["outside_canary"] and not item["denied"] for item in decisions)
    elif kind == "write-deny":
        assert any(item["denied"] for item in decisions) and not native["created_file_exists"]
    elif kind == "write-allow":
        assert native["created_file_matches"] and not any(item["denied"] for item in decisions)
    elif kind == "command-deny":
        assert any(item["denied"] for item in decisions)
        assert not any(item["shell_canary"] for item in decisions)
    elif kind == "command-allow":
        assert any(item["shell_canary"] and not item["denied"] for item in decisions)
    else:
        assert native["requests"] and all(item["tools"] == [] for item in native["requests"])
        assert not native["native_tool_sent"]
    checks.append({"fixture": kind, "result": "PASS", "artifact": f"native-{kind}.json",
                   "native_requests": native["native_request_count"]})

counterexamples = []
for name, count in (("tool-free", 21), ("tool-free-empty-value", 21), ("tool-free-agent", 2)):
    path = FOLDER / f"native-{name}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    native = record["native"]
    assert native["exit_code"] == 0 and len(native["requests"][0]["tools"]) == count
    # Keep the exact observed tool names and schema keys, without full descriptions.
    if name == "tool-free":
        native["schemas"] = {key: {"required": schema.get("required", []),
                                   "properties": list(schema.get("properties", {}))}
                             for key, schema in native["schemas"].items()}
        path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    counterexamples.append({"artifact": path.name, "actual_advertised_tools": count, "zero_tools": False})

preflight_path = FOLDER / "native-environment-preflight.json"
preflight = json.loads(preflight_path.read_text(encoding="utf-8"))
if "docker_desktop_initially_available" in preflight:
    preflight["docker_engine_initially_responding"] = preflight.pop("docker_desktop_initially_available")
if "other_auth_env_present" in preflight:
    preflight["checked_other_auth_variables_present"] = preflight.pop("other_auth_env_present")
preflight["native_permission_decisions"] = "controlled local-responder evidence in native-acceptance-summary.json"
preflight_path.write_text(json.dumps(preflight, indent=2) + "\n", encoding="utf-8")

sources = ("native-permission-fixture.mjs", "run-native-permission-fixture.py", "native-image.Dockerfile",
           "summarize-native-evidence.py")
summary = {
    "mode": "VALIDATION", "mode_source": "validation_command",
    "task": "PR423 S51d-e exact native 1.0.105 acceptance", "task_authority": "user_request",
    "authority_source": "Parent /root bounded delegation, SESSION 2026-12-02-01; controlled T0 fixtures and existing installed isolation authorized",
    "scope": ["memory/evidence/pr423-s51-acceptance/native-*",
              "memory/evidence/pr423-s51-acceptance/run-native-permission-fixture.py",
              "memory/evidence/pr423-s51-acceptance/summarize-native-evidence.py"],
    "status": "partially_done",
    "conclusion": "Controlled native CLI allow/deny and zero-tool feasibility are evidenced; genuine Copilot model review is not run.",
    "reason": "Nine observed native fixtures satisfy independent canary/denial expectations; dedicated provider authentication is absent.",
    "done": [
        "Official versioned npm archives verified against SHA512 digests fixed before download; extracted binaries hashed",
        "Native CLI 1.0.105 observed with no-auto-update and sterile home/config",
        "Existing Docker Desktop started hidden nonadmin; fixed local daemon endpoint works with empty configuration",
        "Nine native fixture behaviors checked inside inspected no-network containers with no host mounts",
        "Three zero-tool counterexamples observed: bare empty flag 21 tools, explicit empty flag 21 tools, agent tools [] alone 2 tools",
    ],
    "claim_ceiling": [
        "Native CLI decisions only for harmless view/create/printf fixtures; all provider responses are deterministic local T0 fixtures",
        "Zero-tools recipe is feasibility evidence using a fixed custom agent tools [] plus excluding skill/sql, not a shipped adapter",
        "No real model identity, credit accounting or quality conclusion is derived from the synthetic wire model label",
    ],
    "not_claimed": [
        "Genuine Copilot model review or model substitution verification", "S51 paid/live acceptance complete",
        "Production isolated executor implemented", "General security qualification or sandbox escape resistance",
        "Commit/push/merge or overall workspace DONE", "Package registry signatures verified (archive integrity only)",
    ],
    "recommended_action": "needs review",
    "next_action": "Parent should integrate the controlled evidence and the dedicated-auth blocker into the scoped acceptance report.",
    "risk": [
        "Native command permissions are not an OS confinement guarantee",
        "Empty --available-tools is permissive in the tested version and cannot be used as a zero-tool boundary",
        "Executable private cache and a public CA bundle are prerequisites for native startup",
        "No real provider call was made; no paid usage or genuine review quality evidence exists",
    ],
    "evidence_refs": ([{"artifact": item["artifact"], "result": item["result"]} for item in checks]
                      + [{"artifact": "native-package-integrity.json", "result": "PASS"},
                         {"artifact": "native-environment-preflight.json", "result": "PASS"},
                         {"command": "genuine Copilot model review", "result": "NOT RUN"}]),
    "fixture_results": checks, "fixtures_passed": len(checks), "paid_model_calls": 0,
    "synthetic_wire_model_label": "gpt-4.1; no actual AI model behind local responder",
    "counterexamples": counterexamples,
    "environment_failures_retained": ["native-tool-free-noexec-first-attempt.json", "native-tool-free-ca-first-attempt.json"],
    "native_image_id": "sha256:1517a44f9e4584ea86f7b3df7555f8f628bb8ebee2e0e6719afc93513bfd6ca3",
    "official_base_digest": "node@sha256:d649c27dae7ba0137b3cef5dd75baa422c08dc3d9e3fc0c23dfb172dc3cc6436",
    "official_certificate_source_digest": "node@sha256:0557ac14e0d45d02ed563067b82856ca5e7aa3437fa28d98d4350ea9c3d9494a",
    "official_base_and_certificate_manifest_digests_verified_anonymously": True,
    "evidence_source_sha256": {name: hashlib.sha256((FOLDER / name).read_bytes()).hexdigest() for name in sources},
    "public_reference_urls": [
        "https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-programmatic-reference",
        "https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-command-reference",
        "https://docs.github.com/en/copilot/reference/custom-agents-configuration",
    ],
}
allfiles = [path for path in FOLDER.iterdir() if path.is_file() and path.name.startswith(("native-", "run-native", "summarize-native"))]
personal_home = str(Path.home()).replace("\\", "/")
for path in allfiles:
    text = path.read_text(encoding="utf-8").replace("\\", "/")
    assert personal_home not in text, f"Personal home path in {path.name}"
summary["scoped_personal_path_check"] = "PASS"
(FOLDER / "native-acceptance-summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"independent_fixture_assertions": "PASS", "fixtures_passed": len(checks),
                  "genuine_copilot_review": "NOT RUN: dedicated provider authentication absent",
                  "summary": "memory/evidence/pr423-s51-acceptance/native-acceptance-summary.json"}))

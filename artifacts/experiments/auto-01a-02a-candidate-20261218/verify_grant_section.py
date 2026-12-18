"""AUTO-02a isolated check: can a Task Packet carry a Mission grant section?

Run from anywhere: python -I artifacts/experiments/auto-01a-02a-candidate-20261218/verify_grant_section.py
Writes only to a temporary directory. Prints one JSON line per check and exits
non-zero if any observation differs from the candidate's V1-V3 statements.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from governance_tools.orchestrator_status import advance, evaluate_many  # noqa: E402

FENCE = "```"
ROUTE = {
    "role": "worker", "tier": "T2", "provider": "openai", "budget_remaining": 8,
    "candidates": [{"id": "primary", "model": "primary", "effort": "high", "provider": "openai",
                    "allowed": True, "available": True, "tier": "T2", "estimated_cost": 4}],
}
GRANT = ("\n## mission authorization\n\n- mission_id: M-example\n"
         "- expires_at: 2026-12-19T00:00:00+08:00\n- push: own PR branch only; merge: never\n")


def packet(directory):
    routes = [dict(ROUTE, stage="build", write_paths=["out/build"], depends_on=[]),
              dict(ROUTE, stage="verify", write_paths=["out/verify"],
                   depends_on=[{"stage": "build", "role": "worker"}])]
    routing = {"run_state": "run-state.md", "routes": routes}
    path = directory / "task.md"
    path.write_bytes((f"## identity\n\n- task_id: AUTO-example\n\n## routing\n\n{FENCE}json\n"
                      f"{json.dumps(routing)}\n{FENCE}\n{GRANT}").encode("utf-8"))
    main = {"thread_id": "main", "invocation_id": "main-turn", "started_at": "2026-11-30T10:00:00Z"}
    state = {"task_id": "AUTO-example", "as_of": "2026-11-30T10:10:00Z", "main": main, "dispatches": []}
    (directory / "run-state.md").write_bytes(
        f"## routing observations\n\n{FENCE}json\n{json.dumps(state)}\n{FENCE}\n".encode("utf-8"))
    return path


def main():
    calls = []

    def dispatch(*args):
        calls.append(args)
        return {"status": "COMPLETED", "evidence_ref": "fixture"}

    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        path = packet(Path(tmp))
        status = [row.get("status") for row in evaluate_many(dict.fromkeys([path]))["packets"]]
        results["V1_extra_section_evaluates"] = status == ["READY"]
        print(json.dumps({"check": "V1", "status": status}))

        approved = hashlib.sha256(path.read_bytes()).hexdigest()
        path.write_bytes(path.read_bytes().replace(b"merge: never", b"merge: allowed"))
        try:
            advance(path, approved_packet_sha256=approved, authorize=lambda *_: True, dispatch=dispatch)
            refused = None
        except ValueError as exc:
            refused = str(exc)
        results["V2_digest_binds_grant"] = refused is not None and not calls
        print(json.dumps({"check": "V2", "refused": refused, "dispatches": len(calls)}))

        result = advance(path, approved_packet_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                         authorize=lambda *_: True, dispatch=dispatch)
        routes = [route["status"] for route in result["advance"]["routes"]]
        results["V3_grant_not_interpreted"] = routes == ["COMPLETED", "COMPLETED"] and len(calls) == 2
        print(json.dumps({"check": "V3", "routes": routes, "dispatches": len(calls)}))

    print(json.dumps(results, sort_keys=True))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

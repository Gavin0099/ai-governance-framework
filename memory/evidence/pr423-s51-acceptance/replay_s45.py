"""Replay the S45 accounting case on two committed revisions using one frozen test fixture."""
import ast
import json
import subprocess
import sys
from pathlib import Path

BASE = "ec369192cc972e7aabe4656f96d00fbebdc34fdb"
FIXTURE = "7910884df763e4d3b37fc9128cb11b4c8c139a7c"
IMAGE = "node@sha256:0557ac14e0d45d02ed563067b82856ca5e7aa3437fa28d98d4350ea9c3d9494a"
MODULES = ("model_select_router", "model_select_dispatch", "copilot_session_state")
HELPERS = {"write_jsonl", "copilot_events", "copilot_state", "_metric", "multi_agent_events"}
CONSTANTS = {"COPILOT_SID", "COPILOT_MODEL", "COPILOT_USAGE", "SUB_MODEL"}

def show(revision, path):
    return subprocess.check_output(["git", "show", f"{revision}:{path}"]).decode("utf-8")

def fixture_source():
    source = show(FIXTURE, "tests/test_model_select_dispatch.py")
    keep = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef) and node.name in HELPERS:
            keep.append(ast.get_source_segment(source, node))
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in CONSTANTS for t in node.targets):
            keep.append(ast.get_source_segment(source, node))
    return "\n\n".join(keep)

GUEST = """
import json, sys
from pathlib import Path
packet = json.load(sys.stdin)
package = Path('/tmp/case/governance_tools')
package.mkdir(parents=True)
for name, source in packet['modules'].items():
    (package / (name + '.py')).write_text(source, encoding='utf-8')
sys.path.insert(0, str(package.parent))
from governance_tools.model_select_dispatch import _copilot_telemetry
exec(packet['fixture'])
work = Path('/tmp/product')
work.mkdir()
state = Path('/tmp/state')
copilot_state(state, work, events=multi_agent_events(work))
try:
    observed = _copilot_telemetry(work, COPILOT_SID, provider='github-copilot',
                                  expected_profile='auto:intelligence', state_root=state)
except ValueError as exc:
    print(json.dumps({'error': str(exc)}))
else:
    print(json.dumps({'effective_model': observed['effective_model'], 'usage': observed['usage'],
                      'agents': observed['model_evidence']['agents']}))
"""

def run(revision):
    inputs = {m: show(revision, f"governance_tools/{m}.py") for m in MODULES}
    args = ["docker", "run", "--pull=never", "--rm", "-i", "--network", "none", "--read-only",
            "--user", "65534:65534", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "32", "--memory", "128m", "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
            "--entrypoint", "/usr/bin/python3", IMAGE, "-IB", "-c", GUEST]
    result = subprocess.run(args, input=json.dumps({"modules": inputs, "fixture": fixture_source()}),
                            capture_output=True, text=True, encoding="utf-8", check=True, timeout=25)
    return json.loads(result.stdout)

if __name__ == "__main__":
    candidate = subprocess.check_output(["git", "rev-parse", "--verify", sys.argv[1] + "^{commit}"], text=True).strip()
    before, after = run(BASE), run(candidate)
    print(json.dumps({"fixture": FIXTURE, "base": BASE, "candidate": candidate, "image": IMAGE,
                      "before": before, "after": after}, sort_keys=True))
    assert before == {"error": "copilot_model_missing_or_conflicting"}
    assert after["effective_model"] == "mai-code-2-flash"
    assert after["usage"]["input_tokens"] == 132 and after["usage"]["cost_usd"] is None
    assert after["agents"]["main"]["models"]["mai-code-2-flash"]["nano_aiu"] == 7795620000
    assert after["agents"]["8e3d7e45"]["models"]["gpt-6-luna"]["nano_aiu"] == 2313928350

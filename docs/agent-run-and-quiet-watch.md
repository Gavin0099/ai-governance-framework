# Running an agent slice and watching it quietly

How to hand a coding agent one approved slice and get told only when something
needs you. The tools already exist: `codex exec` (or any agent CLI), the agent's
own exit, `git`, `gh`, and the harness's background-task notification. Nothing
here is a gate, a daemon or a new tool. It is report-only practice.

## 1. Run one slice

Give the agent the goal, the approved scope and DONE in the prompt. Do not
restate governance rules; the repo's instruction files carry them.

```text
<goal>.
Approved slice: you may edit, build, test and commit on the current branch `<branch>`; do not push.
DONE = <observable check, e.g. `dotnet test <project>` passes> and the change is committed. Report the result when done.
```

```bash
codex exec --json -C <repo> -s workspace-write --add-dir <git-dir> -o <out>/last.txt "<prompt>" > <out>/run.jsonl 2> <out>/run.err
```

- The `workspace-write` sandbox keeps `.git` read-only. For a slice that may
  commit, keep the git directory outside the workspace
  (`git init --separate-git-dir=<git-dir>`) and pass it with `--add-dir`.
- Start it as a background task and let the harness notify you when it exits.
  Do not poll it with `sleep`.

### Select the next approved unit

Take the expected units from the approved Mission and its acceptance items.
Include local diagnostics inside a slice. Keep an item visible even if it has
no Task Packet yet. Building this list by globbing existing packets would
silently drop exactly the work you need to find.

From the framework root, pass that independent mapping of unique task IDs to
packet paths (or `None`) to the existing read-only batch evaluator:

```python
from governance_tools.orchestrator_status import evaluate_many


def inspect_inventory(expected):
    batch = evaluate_many(path for path in expected.values() if path is not None)
    packets = {row["task_packet"]: row for row in batch["packets"]}
    for task_id, path in expected.items():
        if path is None:
            yield task_id, "UNKNOWN", "no packet assigned"
            continue
        row = packets[str(path)]
        if "error" in row:
            yield task_id, "UNKNOWN", row["error"]
        elif row["task_id"] != task_id:
            yield task_id, "UNKNOWN", f"packet identifies {row['task_id']}"
        else:
            yield task_id, row["status"], ""
```

Read each unresolved item alongside the independent results. A `READY` packet
has a free worker slot and at least one eligible route. A sibling can still
have an unresolved attempt in Run State. On resume, let the dispatcher advance
the eligible route and preserve any outstanding reservation for reconciliation.
Check current authority, budget and runtime before dispatch. For a diagnostic
without a packet, check its existing authorization and normal entry point. An empty `summary.next`
only describes the supplied packets. Account for the remaining acceptance
items before reporting that the Mission has no work it can run.

## 2. Judge from the repository, not from the report

When the run ends, check git and rerun the DONE check yourself. The agent's
final text is a claim, not evidence.

- `git log --oneline <base>..HEAD` and `git status --short`: is the work
  committed on the slice branch, is the tree clean, did anything get pushed?
- Reuse a verified DONE result bound to the same candidate and check conditions.
  Rerun the applicable check when either changes or the result is missing.
  For a bug fix, use a targeted pre-fix failure to establish that the new test
  catches the defect.
- Check that the work did not grow beyond the slice: no unrequested renames,
  no new files outside it, no second task started.

For short deterministic reads, batch independent T0 commands in one foreground
tool call. Collect their exit codes and complete outputs inside that call, with
a shared deadline, and return a compact decision summary once. Keep the
relevant error detail available for failures. Use the supervised path below
when the work outlasts the foreground deadline.

## 3. Watch a PR, CI or review quietly

Prefer the harness's completion notification for a running agent. For review,
follow the reviewer role's poll limit and read comments for the exact head.
For CI, bind to one workflow run and its full head SHA. A passing run covers
that workflow only. Each independent required check still needs its own result.

Run the existing T0 command once as a supervised task from the Framework root
and let the harness deliver its exit.

```bash
python -m governance_tools.t0_delivery_status watch OWNER/REPO RUN_ID FULL_SHA watch.log
```

The command logs each observation, prints changed states and sends one stall
notice per stretch of three unchanged polls. Only the terminal attempt fetches
job details. The final line counts jobs by conclusion, excluding the workflow
itself. Consult the log for individual job names and conclusions. A workflow
result does not establish merge eligibility.

Exit 0 requires the bound run to report both `completed` and `success`. Exit 1
means the run completed with another conclusion. Exit 2 means the observation
failed or the time limit expired. In those cases keep the log for diagnosis.

"""AUTO-03a observations only; no PR mutation or merge authority.

The caller supplies T0 transport. Verified App commits, complete workflow YAML,
REST totals, patch hunks and a final PR read bind observations to the same head
and base. Unknown evidence never qualifies. Action code safety is not assessed.
"""
from __future__ import annotations

import base64
from functools import lru_cache
import json
import re
from urllib.parse import quote



UNKNOWN = "UNKNOWN"
SHA = r"[0-9a-fA-F]{40}"
VERSION = r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
ACTION = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*"
USES = re.compile(
    rf"(?P<indent> *)(?P<step>-[ \t]+)?(?P<keyquote>['\"]?)uses(?P=keyquote)[ \t]*:[ \t]*"
    rf"(?P<quote>['\"]?)(?P<action>{ACTION})@(?P<sha>{SHA})(?P=quote)"
    rf"[ \t]+\#[ \t]*(?P<version>{VERSION})[ \t]*"
)
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?")
MAX_WORKFLOW_BYTES = 1_000_000  # Contents API's complete base64 representation.
PIN = re.compile(rf"(?P<action>{ACTION})@(?P<sha>{SHA})")


@lru_cache(maxsize=None)
def _workflow_loader():
    import yaml

    class _WorkflowLoader(yaml.SafeLoader):
        """Require a single, unambiguous tree before comparing workflow content."""

        def compose_node(self, parent, index):
            event = self.peek_event()
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
                raise yaml.composer.ComposerError(
                    None, None, "workflow anchors and aliases are unsupported", event.start_mark)
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            keys = set()
            for key_node, _ in node.value:
                if key_node.tag == "tag:yaml.org,2002:merge":
                    raise yaml.constructor.ConstructorError(
                        None, None, "workflow merge keys are unsupported", key_node.start_mark)
                key = self.construct_object(key_node, deep=deep)
                if key == "<<":
                    raise yaml.constructor.ConstructorError(
                        None, None, "workflow merge keys are unsupported", key_node.start_mark)
                try:
                    duplicate = key in keys
                    keys.add(key)
                except TypeError as exc:
                    raise yaml.constructor.ConstructorError(
                        None, None, "unhashable workflow mapping key", key_node.start_mark) from exc
                if duplicate:
                    raise yaml.constructor.ConstructorError(
                        None, None, "duplicate workflow mapping key", key_node.start_mark)
            return super().construct_mapping(node, deep=deep)

    return yaml, _WorkflowLoader

def _bot(author, *, rest=False):
    if not isinstance(author, dict):
        raise ValueError("missing author identity")
    login = author.get("login")
    kind = author.get("type")
    flag = kind == "Bot" if rest else author.get("is_bot")
    if (not isinstance(login, str) or (not rest and type(flag) is not bool)
            or (rest and kind not in ("Bot", "User", "Organization"))):
        raise ValueError("unverifiable author identity")
    return flag is True and login in ("app/dependabot", "dependabot[bot]")


def _uses(line):
    match = USES.fullmatch(line)
    if not match or any(part in (".", "..") for part in match["action"].split("/")):
        return None
    return match


def _patch(patch, additions, deletions):
    """Return False for a complete non-pin diff; raise on incomplete evidence."""
    if not isinstance(patch, str) or not patch:
        raise ValueError("missing diff patch")
    old, new, seen = [], [], False
    removed = added = old_seen = new_seen = 0
    old_size = new_size = 0
    old_end = new_end = 0
    old_missing, new_missing, previous = set(), set(), None

    def complete():
        if old_seen != old_size or new_seen != new_size:
            raise ValueError("truncated diff hunk")

    def pins_only():
        if len(old) != len(new) or old_missing != new_missing:
            return False
        for before, after in zip(old, new):
            a, b = _uses(before), _uses(after)
            if (a is None or b is None or a["indent"] != b["indent"]
                    or a["step"] != b["step"]
                    or a["action"] != b["action"]
                    or a["sha"].lower() == b["sha"].lower()
                    or a["version"] == b["version"]):
                return False
        return True

    acceptable = True
    # splitlines accepts CRLF without treating ordinary trailing spaces as code.
    for line in patch.splitlines():
        match = HUNK.fullmatch(line)
        if match:
            if seen:
                complete()
                acceptable = pins_only() and acceptable
            old_start, new_start = int(match[1]), int(match[3])
            if seen and (old_start < old_end or new_start < new_end):
                raise ValueError("overlapping diff hunks")
            old_size = int(match[2]) if match[2] is not None else 1
            new_size = int(match[4]) if match[4] is not None else 1
            old_end, new_end = old_start + old_size, new_start + new_size
            old_seen = new_seen = 0
            old, new, seen = [], [], True
            old_missing, new_missing, previous = set(), set(), None
        elif not seen:
            raise ValueError("invalid diff header")
        elif line.startswith("-"):
            old.append(line[1:])
            removed += 1
            old_seen += 1
            previous = "-"
        elif line.startswith("+"):
            new.append(line[1:])
            added += 1
            new_seen += 1
            previous = "+"
        elif line.startswith(" "):
            # Pair within a single change block: never pair across a step.
            acceptable = pins_only() and acceptable
            old, new = [], []
            old_missing, new_missing = set(), set()
            old_seen += 1
            new_seen += 1
            previous = " "
        elif line == "\\ No newline at end of file":
            # An identical annotation on both sides is unchanged formatting.
            # Adding/removing the final newline is outside a pin replacement.
            if previous == "-":
                old_missing.add(len(old) - 1)
            elif previous == "+":
                new_missing.add(len(new) - 1)
            elif previous != " ":
                raise ValueError("invalid missing-newline annotation")
            previous = None
        else:
            raise ValueError("unverifiable diff line")
    complete()
    if not seen or added != additions or removed != deletions:
        raise ValueError("diff counts mismatch or truncation")
    return acceptable and pins_only() and added > 0


def _get(runner, endpoint):
    return json.loads(runner(["gh", "api", endpoint], timeout=15))


def _workflow(runner, repo, path, ref):
    """Read the full UTF-8 blob at an immutable ref; no download URL fallback."""
    data = _get(runner, f"repos/{repo}/contents/{quote(path, safe='/')}?ref={quote(ref, safe='')}")
    size = data["size"]
    if (data["type"] != "file" or data["encoding"] != "base64"
            or type(size) is not int or not 0 < size <= MAX_WORKFLOW_BYTES
            or data.get("truncated", False) is not False):
        raise ValueError("unavailable, oversized or truncated workflow content")
    encoded = data["content"]
    if not isinstance(encoded, str) or len(encoded) > 2 * MAX_WORKFLOW_BYTES:
        raise ValueError("missing or oversized workflow encoding")
    raw = base64.b64decode(encoded.replace("\n", "").replace("\r", ""), validate=True)
    if len(raw) != size:
        raise ValueError("truncated workflow content or size mismatch")
    # yaml.load also requires a single document; the loader rejects ambiguity
    # before SafeLoader can overwrite duplicate keys or flatten merge keys.
    yaml, loader = _workflow_loader()
    return yaml.load(raw.decode("utf-8"), Loader=loader)


def _without_pins(document):
    """Copy only the actual jobs.*.steps[*].uses fields out of the structure.

    The loader has already rejected aliases and ambiguous mappings.
    Reusable job workflows deliberately stay ordinary in this bounded class.
    """
    if not isinstance(document, dict) or not isinstance(document.get("jobs"), dict):
        raise ValueError("workflow has no jobs mapping")
    jobs, pins = {}, {}
    for job_id, job in document["jobs"].items():
        if not isinstance(job, dict) or "uses" in job:
            raise ValueError("reusable or invalid workflow job; count normally")
        steps = job.get("steps")
        if not isinstance(steps, list):
            raise ValueError("workflow job has no steps list")
        copied = []
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ValueError("invalid workflow step")
            if "uses" in step:
                pins[job_id, index] = step["uses"]
                copied.append({key: value for key, value in step.items() if key != "uses"})
            else:
                copied.append(step)
        jobs[job_id] = dict(job, steps=copied)
    return dict(document, jobs=jobs), pins


def _same(before, after):
    """YAML scalar types matter (Python otherwise equates True with 1)."""
    if type(before) is not type(after):
        return False
    if isinstance(before, dict):
        return (before.keys() == after.keys()
                and all(_same(value, after[key]) for key, value in before.items()))
    if isinstance(before, list):
        return len(before) == len(after) and all(_same(a, b) for a, b in zip(before, after))
    return before == after


def _workflow_pins_only(before, after):
    old_structure, old_pins = _without_pins(before)
    new_structure, new_pins = _without_pins(after)
    if not _same(old_structure, new_structure) or old_pins.keys() != new_pins.keys():
        return False
    changes = 0
    for position, old in old_pins.items():
        new = new_pins[position]
        if _same(old, new):
            continue
        if not isinstance(old, str) or not isinstance(new, str):
            return False
        a, b = PIN.fullmatch(old), PIN.fullmatch(new)
        if (a is None or b is None or a["action"] != b["action"]
                or any(part in (".", "..") for part in a["action"].split("/"))
                or a["sha"].lower() == b["sha"].lower()):
            return False
        changes += 1
    return changes > 0


def _binding(pr):
    """Exclude repository counters/timestamps unrelated to this PR snapshot."""
    head, base, user = pr["head"], pr["base"], pr["user"]
    head_repo = head.get("repo")
    counts = tuple(pr[key] for key in ("number", "commits", "changed_files", "additions", "deletions"))
    if any(type(value) is not int for value in counts):
        raise ValueError("invalid PR snapshot counts")
    return (pr["state"], head["sha"], head["ref"],
            head_repo["full_name"].casefold() if head_repo is not None else None,
            base["sha"], base["ref"], base["repo"]["full_name"].casefold(),
            user["login"], user["type"], counts)


def _pages(runner, endpoint, total, *, maximum):
    if type(total) is not int or not 0 < total <= maximum:
        raise ValueError("unverifiable or API-capped list total")
    rows = []
    while len(rows) < total:
        page = _get(runner, f"{endpoint}?per_page=100&page={len(rows) // 100 + 1}")
        expected = min(100, total - len(rows))
        if not isinstance(page, list) or len(page) != expected:
            raise ValueError("truncated or changing list")
        rows.extend(page)
    return rows


def _ci(runner, repo, head):
    """Observe all latest exact-head CI contexts, including optional failures."""
    owner, name = repo.split("/")
    query = """query($owner:String!, $name:String!, $head:String!, $cursor:String) {
      repository(owner:$owner,name:$name) { object(expression:$head) { ... on Commit {
        oid statusCheckRollup { contexts(first:100,after:$cursor) {
          totalCount pageInfo { hasNextPage endCursor }
          nodes { __typename ... on CheckRun { id status conclusion }
                  ... on StatusContext { id state } }
        } }
      } } }
    }"""
    cursor, total, seen, cursors = None, None, set(), set()
    failed = False
    while True:
        args = ["gh", "api", "graphql", "-f", f"query={query}",
                "-f", f"owner={owner}", "-f", f"name={name}"]
        if cursor is not None:
            args += ["-f", f"cursor={cursor}"]
        args += ["-f", f"head={head}"]
        data = json.loads(runner(args, timeout=15))
        if data.get("errors"):
            raise ValueError("CI query failed")
        commit = data["data"]["repository"]["object"]
        if commit["oid"] != head:
            raise ValueError("CI HEAD mismatch")
        rollup = commit["statusCheckRollup"]
        if rollup is None and total is None:
            return "absent"
        conn = rollup["contexts"]
        count, nodes, page = conn["totalCount"], conn["nodes"], conn["pageInfo"]
        if (type(count) is not int or count < 0 or not isinstance(nodes, list)
                or (total is not None and total != count) or type(page["hasNextPage"]) is not bool):
            raise ValueError("invalid CI pagination")
        total = count
        for node in nodes:
            identity = node["id"]
            if not isinstance(identity, str) or not identity or identity in seen:
                raise ValueError("invalid or repeated CI context")
            seen.add(identity)
            if node["__typename"] == "CheckRun":
                if node["status"] not in ("QUEUED", "IN_PROGRESS", "COMPLETED", "WAITING", "REQUESTED", "PENDING"):
                    raise ValueError("unknown CI status")
                if node["status"] == "COMPLETED":
                    if node["conclusion"] not in ("SUCCESS", "SKIPPED", "NEUTRAL", "FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STALE", "STARTUP_FAILURE"):
                        raise ValueError("unknown CI conclusion")
                    failed |= node["conclusion"] not in ("SUCCESS", "SKIPPED", "NEUTRAL")
            elif node["__typename"] == "StatusContext":
                if node["state"] not in ("SUCCESS", "PENDING", "EXPECTED", "FAILURE", "ERROR"):
                    raise ValueError("unknown CI state")
                failed |= node["state"] in ("FAILURE", "ERROR")
            else:
                raise ValueError("unknown CI context")
        if len(seen) > total:
            raise ValueError("CI count mismatch")
        if not page["hasNextPage"]:
            if len(seen) != total:
                raise ValueError("truncated CI")
            return "failed" if failed else "no_failure_observed"
        cursor = page["endCursor"]
        if not nodes or not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise ValueError("truncated CI pagination")
        cursors.add(cursor)


def classify(repo, number, row, runner):
    result = {"classification": UNKNOWN, "reason": "", "head": row.get("headRefOid")}

    def ordinary(reason):
        return dict(result, classification="ordinary", reason=reason)

    try:
        if not _bot(row.get("author")):
            return ordinary("author is not the Dependabot App")
        branch = row.get("headRefName")
        if not isinstance(branch, str):
            raise ValueError("missing head branch")
        if not branch.startswith("dependabot/github_actions/") or branch == "dependabot/github_actions/":
            return ordinary("not a github-actions Dependabot branch")
        if row.get("baseRefName") is None:
            raise ValueError("missing base")
        if row["baseRefName"] != "main":
            return ordinary("base is not main")
        head = row["headRefOid"]
        if not isinstance(head, str) or not re.fullmatch(SHA, head):
            raise ValueError("invalid HEAD")
        endpoint = f"repos/{repo}/pulls/{number}"
        pr = _get(runner, endpoint)
        if (type(pr["number"]) is not int or pr["number"] != number
                or pr["state"] != "open" or pr["head"]["sha"] != head
                or pr["head"]["ref"] != branch or pr["base"]["ref"] != "main"
                or pr["base"]["repo"]["full_name"].casefold() != repo.casefold()
                or not re.fullmatch(SHA, pr["base"]["sha"]) or not _bot(pr["user"], rest=True)):
            raise ValueError("PR identity changed or unverifiable")
        files = _pages(runner, endpoint + "/files", pr["changed_files"], maximum=3000)
        commits = _pages(runner, endpoint + "/commits", pr["commits"], maximum=250)
        identities = [commit["sha"] for commit in commits]
        if (len(set(identities)) != len(commits) or identities[-1] != head
                or any(not isinstance(sha, str) or not re.fullmatch(SHA, sha) for sha in identities)):
            raise ValueError("incomplete or mismatched commits")
        for commit in commits:
            if not _bot(commit["author"], rest=True) or not _bot(commit["committer"], rest=True):
                return ordinary("non-Dependabot commit author or committer (human appended or authored)")
            if commit["commit"]["verification"]["verified"] is not True:
                return ordinary("commit lacks verified GitHub App signature")
        comparison = _get(runner, f"repos/{repo}/compare/{pr['base']['sha']}...{head}")
        merge_base = comparison["merge_base_commit"]["sha"]
        if not isinstance(merge_base, str) or not re.fullmatch(SHA, merge_base):
            raise ValueError("missing or invalid PR merge base")
        names, added, removed = set(), 0, 0
        pin_only = True
        for file in files:
            name = file["filename"]
            if name in names:
                raise ValueError("duplicate file")
            names.add(name)
            if not re.fullmatch(r"\.github/workflows/[^/]+\.yml", name):
                return ordinary("file outside .github/workflows/*.yml")
            if file["status"] != "modified" or file.get("previous_filename"):
                return ordinary("workflow added, deleted or renamed")
            additions, deletions = file["additions"], file["deletions"]
            if any(type(n) is not int or n < 0 for n in (additions, deletions)):
                raise ValueError("invalid file diff counts")
            added += additions
            removed += deletions
            patch_only = _patch(file.get("patch"), additions, deletions)
            before = _workflow(runner, repo, name, merge_base)
            head_repo = pr["head"].get("repo")
            after = _workflow(runner, head_repo["full_name"] if head_repo else repo, name, head)
            pin_only = _workflow_pins_only(before, after) and patch_only and pin_only
        if any(type(pr[key]) is not int or pr[key] != value
               for key, value in (("additions", added), ("deletions", removed))):
            raise ValueError("truncated aggregate diff")
        if not pin_only:
            return ordinary("workflow structure or diff changes more than same-action SHA and version comment")
        result["ci"] = _ci(runner, repo, head)
        if result["ci"] == "failed":
            return ordinary("CI failed; general candidate requiring attention")
        # Re-read after all paginated sources; no exemption from a moving PR.
        final = _get(runner, endpoint)
        if _binding(final) != _binding(pr):
            raise ValueError("PR changed during maintenance observation")
        return dict(result, classification="maintenance", reason="verified Dependabot commits; complete YAML same-action pin/version replacement")
    except Exception as exc:
        return dict(result, classification=UNKNOWN, reason=str(exc) or type(exc).__name__)


def shadow(observations, runner, mode, limit, basis, *, links=(), expected=None, parked=()):
    """Cap by PR, keeping linked unpublished development and mixed units counted."""
    prs = {}
    for key, row in observations.items():
        repo, _, number = key.partition("#")
        prs[key] = classify(repo, int(number), row, runner)
    linked = {pr.casefold(): unit for unit, pr, _ in links}
    groups = {}
    for key in sorted(prs, key=lambda k: (k.partition("#")[0], int(k.partition("#")[2]))):
        unit = linked.get(key)
        groups.setdefault(("unit", unit) if unit is not None else ("pr", key), []).append(key)
    selected, overflow = [], []
    for (kind, identity), keys in groups.items():
        if any(prs[key]["classification"] != "maintenance" for key in keys):
            continue
        if kind == "unit" and (identity in parked or (expected or {}).get(identity) is not None):
            for key in keys:
                prs[key]["capacity_reason"] = "linked development Packet or Owner-parked unit remains counted by existing rules"
            continue
        if type(limit) is not int or len(selected) + len(keys) > limit:
            overflow.extend(keys)
            for key in keys:
                prs[key]["capacity_reason"] = "maintenance cap exceeded or unknown; count normally"
        else:
            selected.extend(keys)
    return {"mode": mode, "mode_basis": basis, "limit": limit, "prs": prs,
            "shadow_exempt_prs": selected, "overflow_prs": overflow,
            "exempt_prs": selected if mode == "on" else []}

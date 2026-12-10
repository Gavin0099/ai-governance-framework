"""Build and verify integration branches using Git plumbing."""
import argparse
import json
import re
import subprocess
import sys


def _git(repo, *args):
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repo), *args], capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=False,
        )
    except OSError as exc:
        raise ValueError(str(exc)) from exc


def _commit(repo, revision):
    result = _git(repo, "rev-parse", "--verify", "--end-of-options",
                  str(revision) + "^{commit}")
    if result.returncode:
        raise ValueError("invalid commit: " + str(revision))
    return result.stdout.strip()


def _members(repo, members):
    try:
        items = list(members)
        if not items:
            raise ValueError("at least one member is required")
        seen = set()
        normalized = []
        for pr, sha in items:
            if (type(pr) is not int or not isinstance(sha, str)
                    or not re.fullmatch(r"[0-9a-f]{40}", sha)):
                raise ValueError("invalid member")
            if sha in seen or _commit(repo, sha) != sha:
                raise ValueError("duplicate or invalid member commit")
            seen.add(sha)
            normalized.append((pr, sha))
        return normalized
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid members: " + str(exc)) from exc


def _merge_tree(repo, first, second):
    result = _git(repo, "merge-tree", "--write-tree", first, second)
    if result.returncode == 1:
        return None
    if result.returncode:
        raise ValueError("merge-tree failed: " + result.stderr.strip())
    return result.stdout.splitlines()[0]


def build(repo, base, members, branch):
    base = _commit(repo, base)
    members = _members(repo, members)
    if not isinstance(branch, str) or not branch:
        raise ValueError("invalid branch")
    ref = "refs/heads/" + branch
    if _git(repo, "rev-parse", "--verify", "--quiet", ref).returncode == 0:
        raise ValueError("branch already exists")
    current = base
    merged = []
    for pr, sha in members:
        if sha == current:
            raise ValueError("member is equal to current chain tip")
        tree = _merge_tree(repo, current, sha)
        if tree is None:
            return {"status": "CONFLICT", "base": base, "head": None,
                    "branch": branch, "members": merged,
                    "conflict": {"pr": pr, "sha": sha}}
        result = _git(repo, "commit-tree", tree, "-p", current, "-p", sha,
                      "-m", f"Merge PR #{pr} ({sha})")
        if result.returncode:
            raise ValueError("commit-tree failed: " + result.stderr.strip())
        current = result.stdout.strip()
        merged.append({"pr": pr, "sha": sha, "merge": current})
    result = _git(repo, "update-ref", ref, current, "0" * len(current))
    if result.returncode:
        raise ValueError("cannot create branch: " + result.stderr.strip())
    return {"status": "BUILT", "base": base, "head": current, "branch": branch,
            "members": merged, "conflict": None}


def verify(repo, base, head, members):
    base = _commit(repo, base)
    head = _commit(repo, head)
    members = list(members)
    current = head
    reasons = []
    for member in reversed(members):
        if current == base:
            reasons.append("chain shorter than members")
            break
        result = _git(repo, "cat-file", "-p", current)
        if result.returncode:
            reasons.append("cannot read commit")
            break
        headers = result.stdout.split("\n\n", 1)[0].splitlines()
        parents = [line[7:] for line in headers if line.startswith("parent ")]
        trees = [line[5:] for line in headers if line.startswith("tree ")]
        if len(parents) != 2 or len(trees) != 1:
            reasons.append("commit is not a two-parent merge")
            break
        try:
            expected = member[1]
        except (IndexError, TypeError):
            reasons.append("invalid member")
            break
        if parents[1] != expected:
            reasons.append("member order or parent mismatch")
        tree = _merge_tree(repo, parents[0], parents[1])
        if tree is None or tree != trees[0]:
            reasons.append("merge tree mismatch")
        current = parents[0]
    if current != base:
        reasons.append("chain does not end at base")
    return {"status": "MISMATCH" if reasons else "VERIFIED", "base": base,
            "head": head, "reasons": reasons}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("build", "verify"))
    parser.add_argument("--repo", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--member", action="append", required=True)
    parser.add_argument("--branch")
    parser.add_argument("--head")
    try:
        args = parser.parse_args(argv)
        if args.action == "build" and (not args.branch or args.head):
            raise ValueError("build requires --branch and does not accept --head")
        if args.action == "verify" and (not args.head or args.branch):
            raise ValueError("verify requires --head and does not accept --branch")
        members = []
        for item in args.member:
            pr, sha = item.split("=", 1)
            members.append((int(pr), sha))
        if args.action == "build":
            result = build(args.repo, args.base, members, args.branch)
        else:
            result = verify(args.repo, args.base, args.head, members)
    except SystemExit as exc:
        return int(exc.code)
    except (ValueError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0 if result["status"] in ("BUILT", "VERIFIED") else 3


if __name__ == "__main__":
    sys.exit(main())

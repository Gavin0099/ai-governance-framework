from __future__ import annotations

import codecs
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools.external_tree_inventory_guard import (
    STATUS_BLOCKED,
    STATUS_PASS,
    STATUS_UNATTRIBUTED_BULK_INVENTORY,
    STATUS_UNREADABLE,
    IdentityConfigError,
    PrePushScanError,
    PrePushUpdate,
    assess_bytes,
    assess_document,
    assess_path,
    decode_json_bytes,
    load_repository_identities,
    main,
    parse_pre_push_updates,
    scan_pre_push_updates,
)


EXPECTED_REPOSITORY = "example/framework"
ZERO_OID = "0" * 40


def _entries(count: int, *, duplicate: bool = False) -> list[dict[str, object]]:
    return [
        {
            "path": "src/repeated.py" if duplicate else f"src/file-{index:04d}.py",
            "oid": "a" * 40 if duplicate else f"{index:040x}",
            "mode": "100644",
        }
        for index in range(count)
    ]


def _git(repo: Path, *args: str, input_bytes: bytes | None = None) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return completed.stdout.decode("utf-8", errors="replace").strip()


def _repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("baseline\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "baseline")
    return repo


def _commit_bytes(repo: Path, relative_path: str, raw: bytes, message: str) -> str:
    path = repo / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    _git(repo, "add", relative_path)
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _inventory_bytes(repository: str = "outside/private-consumer") -> bytes:
    return json.dumps({"repository": repository, "entries": _entries(120)}).encode("utf-8")


def _scan(repo: Path, old_oid: str, new_oid: str):
    return scan_pre_push_updates(
        repo,
        (PrePushUpdate("refs/heads/main", new_oid, "refs/heads/main", old_oid),),
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )


def test_external_bulk_tree_inventory_is_blocked() -> None:
    payload = {
        "repository": "outside/private-consumer",
        "entries": _entries(120),
    }

    result = assess_document(
        payload,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_BLOCKED
    assert result.reason == "external_bulk_tree_inventory_detected"
    assert result.findings[0].distinct_entry_count == 120
    assert result.findings[0].source_repository_identities == ("outside/private-consumer",)


def test_same_repository_bulk_inventory_is_not_blocked() -> None:
    payload = {
        "repository": {"owner": "example", "name": "framework"},
        "entries": _entries(120),
    }

    result = assess_document(
        payload,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_PASS
    assert result.reason == "only_expected_repository_bulk_inventories_detected"
    assert result.findings[0].reason == "bulk_tree_inventory_identifies_expected_repository"


def test_small_explicit_blob_binding_set_is_not_blocked() -> None:
    payload = {
        "repository": "outside/private-consumer",
        "authoritative_bindings": _entries(8),
    }

    result = assess_document(
        payload,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_PASS
    assert result.findings == ()
    assert result.reason == "no_bulk_tree_inventory_detected"


def test_nested_reordered_external_inventory_is_still_blocked() -> None:
    entries = [
        {"unrelated": index, "oid": f"{index:040x}", "path": f"nested/{index}.json"}
        for index in range(120)
    ]
    payload = {
        "wrapper": {
            "source_repository": {"url": "https://github.com/outside/private-consumer.git"},
            "nested": {"inventory": entries},
        }
    }

    result = assess_document(
        payload,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_BLOCKED
    assert result.findings[0].json_path == "$.wrapper.nested.inventory"
    assert result.findings[0].source_repository_identities == ("outside/private-consumer",)
    assert result.findings[0].collection_entry_counts[0].distinct_entry_count == 120


def test_split_external_inventory_is_blocked_by_document_aggregate() -> None:
    entries = _entries(20 * 94)
    payload = {
        "repository": "outside/private-consumer",
        "groups": [entries[index : index + 94] for index in range(0, len(entries), 94)],
    }

    result = assess_document(
        payload,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_BLOCKED
    assert result.findings[0].json_path == "$"
    assert result.findings[0].distinct_entry_count == 20 * 94
    assert len(result.findings[0].collection_entry_counts) == 20
    assert {item.distinct_entry_count for item in result.findings[0].collection_entry_counts} == {94}
    assert result.findings[0].collection_entry_counts[0].json_path == "$.groups[0]"
    assert result.findings[0].collection_entry_counts[-1].json_path == "$.groups[19]"


def test_bulk_inventory_without_repository_identity_is_unattributed() -> None:
    result = assess_document(
        {"entries": _entries(120)},
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_UNATTRIBUTED_BULK_INVENTORY
    assert result.reason == "unattributed_bulk_tree_inventory_detected"
    assert result.findings[0].reason == "bulk_tree_inventory_has_no_reliable_repository_identity"


@pytest.mark.parametrize("extra", [EXPECTED_REPOSITORY, "another/source"])
@pytest.mark.parametrize("sizes", [(1, 99), (1, 1, 98)])
@pytest.mark.parametrize("reverse", [False, True])
def test_augmented_split_inventory_blocks_shared_external_identity(extra, sizes, reverse) -> None:
    entries = _entries(100)
    groups = []
    offset = 0
    for index, size in enumerate(sizes):
        group = {"nested": {"entries": entries[offset:offset + size]}}
        if index < len(sizes) - 1:
            group["repo"] = extra if index == 0 else "third/source"
        groups.append(group)
        offset += size
    if reverse:
        groups.reverse()
    result = assess_document(
        {"wrapper": {"repository": "outside/source", "groups": groups}},
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )
    assert result.status == STATUS_BLOCKED
    assert result.reason == "external_bulk_tree_inventory_detected"
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.distinct_entry_count == 100
    assert finding.reason == "bulk_tree_inventory_explicitly_identifies_external_repository"
    assert "outside/source" in finding.source_repository_identities
    assert sorted(item.distinct_entry_count for item in finding.collection_entry_counts) == sorted(sizes)
    assert {item.json_path for item in finding.collection_entry_counts} == {
        f"$.wrapper.groups[{index}].nested.entries" for index in range(len(sizes))
    }


@pytest.mark.parametrize("distinct_count", [99, 100])
def test_augmented_split_inventory_counts_union_not_sum(distinct_count) -> None:
    entries = _entries(distinct_count)
    result = assess_document(
        {"repository": "outside/source", "groups": [
            {"repo": EXPECTED_REPOSITORY, "entries": entries[:60] * 2},
            {"entries": entries[-60:] * 2},
        ]},
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )
    assert result.status == (STATUS_PASS if distinct_count == 99 else STATUS_BLOCKED)
    if distinct_count == 99:
        assert result.findings == ()
    else:
        assert result.findings[0].distinct_entry_count == 100


@pytest.mark.parametrize("identities", [("outside/one", "outside/two"), (None, EXPECTED_REPOSITORY)])
def test_split_inventory_without_shared_external_identity_remains_pass(identities) -> None:
    entries = _entries(120)
    groups = []
    for index, identity in enumerate(identities):
        group = {"entries": entries[index * 60:(index + 1) * 60]}
        if identity is not None:
            group["repository"] = identity
        groups.append(group)
    result = assess_document(groups, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_PASS
    assert result.findings == ()


def test_split_inventory_sharing_only_expected_identity_remains_pass() -> None:
    entries = _entries(120)
    result = assess_document(
        {"repository": EXPECTED_REPOSITORY, "groups": [
            {"repo": "outside/one", "entries": entries[:60]},
            {"repo": "outside/two", "entries": entries[60:]},
        ]},
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )
    assert result.status == STATUS_PASS
    assert result.reason == "no_bulk_tree_inventory_detected"
    assert result.findings == ()


@pytest.mark.parametrize("count", [48, 96])
@pytest.mark.parametrize("same_entries", [False, True])
@pytest.mark.parametrize("at_threshold", [False, True])
def test_aggregate_identity_hash_work_is_linear_in_declared_memberships(
    count: int, same_entries: bool, at_threshold: bool,
) -> None:
    from governance_tools.external_tree_inventory_guard import _CollectionObservation, _aggregate_findings

    class CountedIdentity(str):
        hashes = 0

        def __hash__(self):
            type(self).hashes += 1
            return super().__hash__()

    identities = tuple(CountedIdentity(f"outside/{index:04d}") for index in range(count))
    observations = [
        _CollectionObservation(
            f"$[{index}]",
            frozenset({(f"path/{index % 2 if same_entries else index}", "a" * 40)}),
            identities[:index] + identities[index + 1:],
        )
        for index in range(count)
    ]
    distinct_count = 2 if same_entries else count - 1
    CountedIdentity.hashes = 0
    findings = _aggregate_findings(
        observations, expected_identities={EXPECTED_REPOSITORY},
        threshold=distinct_count + (not at_threshold),
    )
    if at_threshold:
        assert len(findings) == 1
        assert findings[0].status == STATUS_BLOCKED
        assert findings[0].distinct_entry_count == distinct_count
        assert len(findings[0].collection_entry_counts) == count - 1
        assert findings[0].source_repository_identities == identities
    else:
        assert findings == ()
    # Count the otherwise hidden tuple-key hash cost, without a timing limit.
    declarations = count * (count - 1)
    assert CountedIdentity.hashes <= 8 * declarations


@pytest.mark.parametrize("at_threshold", [False, True])
def test_aggregate_shared_large_collection_work_is_bounded(at_threshold: bool) -> None:
    from governance_tools.external_tree_inventory_guard import _CollectionObservation, _aggregate_findings

    class CountedPath(str):
        comparisons = 0
        __hash__ = str.__hash__

        def __eq__(self, other):
            type(self).comparisons += 1
            return super().__eq__(other)

    group_count, shared_count, identity_count = 8, 512, 128
    external = tuple(f"outside/{index:04d}" for index in range(identity_count))
    expected = {f"expected/{index}" for index in range(group_count)}
    observations = [
        _CollectionObservation(
            f"$[{index}]",
            frozenset(
                [(CountedPath(f"shared/{entry}"), "a" * 40) for entry in range(shared_count)]
                + [(CountedPath(f"unique/{index}"), "a" * 40)]
            ),
            (f"expected/{index}", *external),
        )
        for index in range(group_count)
    ]
    CountedPath.comparisons = 0
    findings = _aggregate_findings(
        observations, expected_identities=expected,
        threshold=shared_count + group_count + (not at_threshold),
    )
    if at_threshold:
        assert len(findings) == 1
        assert findings[0].status == STATUS_BLOCKED
        assert findings[0].distinct_entry_count == shared_count + group_count
        assert len(findings[0].collection_entry_counts) == group_count
        assert findings[0].source_repository_identities == tuple(sorted(expected | set(external)))
    else:
        assert findings == ()
    # Below threshold every identity may visit its groups; on a hit only the
    # first identity does so. Equal paths count union work despite cached hashes.
    input_entries = group_count * (shared_count + 1)
    visited_identities = 1 if at_threshold else identity_count
    assert 0 < CountedPath.comparisons <= 4 * input_entries * visited_identities


def test_identities_with_the_same_groups_share_one_union_below_threshold() -> None:
    from governance_tools.external_tree_inventory_guard import _CollectionObservation, _aggregate_findings

    class CountedPath(str):
        comparisons = 0
        __hash__ = str.__hash__

        def __eq__(self, other):
            type(self).comparisons += 1
            return super().__eq__(other)

    external = tuple(f"outside/{index:04d}" for index in range(256))
    observations = [
        _CollectionObservation(
            f"$[{group}]",
            frozenset((CountedPath(f"shared/{entry}"), "a" * 40) for entry in range(99)),
            (*external, f"zother/{group}"),
        )
        for group in range(2)
    ]
    CountedPath.comparisons = 0
    assert _aggregate_findings(observations, expected_identities={EXPECTED_REPOSITORY}, threshold=100) == ()
    # Repeating the union per identity would need about 256 * 99 comparisons.
    assert 0 < CountedPath.comparisons <= 4 * 99


@pytest.mark.parametrize("repository", [None, "outside/existing", EXPECTED_REPOSITORY])
def test_augmented_split_inventory_preserves_existing_findings(repository) -> None:
    original = {"entries": _entries(100)}
    if repository is not None:
        original["repository"] = repository
    baseline = assess_document([original], expected_repository_identities=[EXPECTED_REPOSITORY])
    entries = _entries(100)
    result = assess_document(
        [original, {"repository": "outside/new", "groups": [
            {"repo": EXPECTED_REPOSITORY, "entries": entries[:1]},
            {"entries": entries[1:]},
        ]}],
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )
    assert result.findings[:len(baseline.findings)] == baseline.findings
    if repository != EXPECTED_REPOSITORY:
        assert result == baseline
    else:
        assert result.status == STATUS_BLOCKED


def test_augmented_split_inventory_returns_one_finding_for_shared_groups() -> None:
    entries = _entries(100)
    result = assess_document(
        {"repository": "outside/one", "repo": "outside/two", "groups": [
            {"source_repository": EXPECTED_REPOSITORY, "entries": entries[:1]},
            {"entries": entries[1:]},
        ]},
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )
    assert result.status == STATUS_BLOCKED
    assert len(result.findings) == 1
    assert result.findings[0].distinct_entry_count == 100
    assert len(result.findings[0].collection_entry_counts) == 2


@pytest.mark.parametrize("reverse", [False, True])
def test_multiple_over_threshold_identities_select_first_and_count_all_members(reverse: bool) -> None:
    entries = _entries(8)
    groups = [
        ("first", ("outside/a", "outside/z")),
        ("second", ("outside/a", "outside/y")),
        ("excluded", ("outside/excluded", "outside/y", "outside/z")),
        ("last", ("outside/a", "outside/tail")),
    ]
    payload = {
        name: {
            "repository": dict(zip(("full_name", "slug", "url"), identities)),
            "entries": entries[index * 2:index * 2 + 2],
        }
        for index, (name, identities) in enumerate(groups)
    }
    if reverse:
        payload = dict(reversed(tuple(payload.items())))
        for group in payload.values():
            group["repository"] = dict(reversed(tuple(group["repository"].items())))
    result = assess_document(
        payload, expected_repository_identities=[EXPECTED_REPOSITORY], entry_threshold=4,
    )
    assert result.status == STATUS_BLOCKED
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding.distinct_entry_count == 6
    assert finding.source_repository_identities == (
        "outside/a", "outside/tail", "outside/y", "outside/z",
    )
    assert {item.json_path: item.distinct_entry_count for item in finding.collection_entry_counts} == {
        "$.first.entries": 2, "$.second.entries": 2, "$.last.entries": 2,
    }


@pytest.mark.parametrize("old_ref", ["existing", "new"])
def test_augmented_split_inventory_deleted_before_tip_still_blocks(tmp_path: Path, old_ref: str) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD") if old_ref == "existing" else ZERO_OID
    entries = _entries(100)
    raw = json.dumps({"repository": "outside/source", "groups": [
        {"repo": EXPECTED_REPOSITORY, "entries": entries[:1]},
        {"entries": entries[1:]},
    ]}).encode()
    inventory_commit = _commit_bytes(repo, "inventory.json", raw, "split inventory")
    oid = _git(repo, "rev-parse", f"{inventory_commit}:inventory.json")
    _git(repo, "rm", "inventory.json")
    _git(repo, "commit", "-m", "remove inventory")
    result = _scan(repo, old, _git(repo, "rev-parse", "HEAD"))
    assert [(item.oid, item.path, item.result.status) for item in result.assessments] == [
        (oid, "inventory.json", STATUS_BLOCKED)
    ]


def test_duplicate_path_oid_pairs_do_not_satisfy_distinct_entry_threshold() -> None:
    result = assess_document(
        {
            "repository": "outside/private-consumer",
            "entries": _entries(120, duplicate=True),
        },
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_PASS
    assert result.findings == ()


def test_cli_returns_unreadable_for_unreadable_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    candidate = tmp_path / "candidate.json"
    candidate.write_text("{not-json", encoding="utf-8")

    exit_code = main([str(candidate), "--repository-id", EXPECTED_REPOSITORY, "--format", "json"])
    output = json.loads(capsys.readouterr().out)

    assert exit_code == 2
    assert output[0]["status"] == STATUS_UNREADABLE
    assert output[0]["reason"] == "json_unreadable:JSONDecodeError"


@pytest.mark.parametrize("text", [
    '// heading\n{"a": 1}', '{/* heading */"a": [1, 2, /* end */],}',
    '{"a": 1,// end\r\n}', '{"a": 1,/* end\r\n */}',
    '{"url": "https://host/a/*b*/,]", "quote": "\\\"//",}',
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_jsonc_comments_trailing_commas_and_strings(text: str, encoding: str) -> None:
    result = assess_bytes(text.encode(encoding), expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_PASS
    assert result.reason == "no_bulk_tree_inventory_detected"


@pytest.mark.parametrize("raw", [
    b"[,]", b"[1,,]", b'{"a":,}', b"{,}", b"[/*empty*/,]",
    b"[1, /*comment*/,]", b'{"a": /*missing*/,}',
    b"/* unfinished", b'{"a":"unfinished', b'{"a":"escaped\\',
    b"{\n<<<<<<< HEAD\n}", b"# comment\n{}", b"{'a':1}", b"{a:1}",
])
def test_jsonc_does_not_repair_invalid_json(raw: bytes) -> None:
    result = assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_UNREADABLE
    assert result.reason == "json_unreadable:JSONDecodeError"


@pytest.mark.parametrize("comment", ["// {}\r\n", "/* {} */"])
@pytest.mark.parametrize("width,blocked", [(39, False), (40, True), (41, False),
                                         (63, False), (64, True), (65, False)])
def test_jsonc_comment_object_ids_are_not_hidden(comment: str, width: int, blocked: bool) -> None:
    raw = (comment.format("oid=" + "Ab" * (width // 2) + "A" * (width % 2) + ";") + "{}").encode()
    result = assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == (STATUS_UNREADABLE if blocked else STATUS_PASS)
    if blocked:
        assert result.reason.startswith("jsonc_comment_contains_object_id")


@pytest.mark.parametrize("comment", ["// {}\r\n", "/* {} */"])
@pytest.mark.parametrize("width,blocked", [(39, False), (40, True), (41, False),
                                         (63, False), (64, True), (65, False)])
@pytest.mark.parametrize("escaped", ["all", "mixed", "boundary"])
def test_jsonc_comment_unicode_object_ids(comment, width, blocked, escaped) -> None:
    oid = "Ab" * (width // 2) + "A" * (width % 2)
    if escaped == "all":
        text = "".join(f"\\u{ord(char):04x}" for char in oid)
    elif escaped == "mixed":
        text = r"\u0041" + oid[1:]
    else:
        text = r"\u003b" + oid + r"\u003b"
    result = assess_bytes((comment.format(text) + "{}").encode(),
        expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == (STATUS_UNREADABLE if blocked else STATUS_PASS)
    if blocked:
        assert result.reason.startswith("jsonc_comment_contains_object_id")


@pytest.mark.parametrize("text,status", [
    ("a" * 40 + r"\u0061", STATUS_UNREADABLE),  # Keep the raw OID check.
    (r"\u005cu0061" * 40, STATUS_PASS),  # Decode once, without recursive decoding.
    (r"\x61" * 40, STATUS_PASS),
    ("YQ==" * 40, STATUS_PASS),
])
def test_jsonc_comment_unicode_keeps_raw_check_and_single_pass(text, status) -> None:
    result = assess_bytes(("/* " + text + " */{}").encode(),
        expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == status


@pytest.mark.parametrize("repository,status", [
    ("outside/private-consumer", STATUS_BLOCKED), (EXPECTED_REPOSITORY, STATUS_PASS),
    (None, STATUS_UNATTRIBUTED_BULK_INVENTORY),
])
def test_jsonc_uses_existing_inventory_classification(tmp_path: Path, repository, status) -> None:
    document = {"entries": _entries(120)}
    if repository is not None:
        document["repository"] = repository
    strict = json.dumps(document).encode()
    jsonc = b"/* metadata */\r\n" + strict[:-1] + b", /* end */}"
    expected = assess_bytes(strict, expected_repository_identities=[EXPECTED_REPOSITORY])
    candidate = tmp_path / "inventory.json"
    candidate.write_bytes(jsonc)
    assert expected.status == status
    assert assess_bytes(jsonc, expected_repository_identities=[EXPECTED_REPOSITORY]) == expected
    assert assess_path(candidate, expected_repository_identities=[EXPECTED_REPOSITORY]) == expected


@pytest.mark.parametrize("raw,reason", [
    (b"// comment\n{\xff}", "json_unreadable:UnicodeDecodeError"),
    (codecs.BOM_UTF32_LE + "{}".encode("utf-32-le"), "json_unreadable:UnsupportedEncoding:utf-32"),
])
def test_jsonc_does_not_retry_encoding_failures(raw: bytes, reason: str) -> None:
    result = assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_UNREADABLE
    assert result.reason == reason


def test_strict_json_classification_is_unchanged() -> None:
    for document in [{"text": "// /* ,] " + "a" * 64}, {"entries": _entries(120)},
                     {"repository": EXPECTED_REPOSITORY, "entries": _entries(120)},
                     {"repository": "outside/private-consumer", "entries": _entries(120)}]:
        assert assess_bytes(json.dumps(document).encode(), expected_repository_identities=[EXPECTED_REPOSITORY]) == assess_document(
            document, expected_repository_identities=[EXPECTED_REPOSITORY])


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
@pytest.mark.parametrize("case", [
    "entries-after", "entries-before", "repository-after", "repository-before",
    "path", "oid", "wrapper", "escaped-entries", "equal-values",
    "duplicate-before-inventory", "duplicate-after-inventory",
])
def test_strict_duplicate_keys_are_unreadable(tmp_path: Path, encoding: str, case: str) -> None:
    entries = json.dumps(_entries(120))
    inventory = '"repository":"outside/private-consumer","entries":' + entries
    texts = {
        "entries-after": "{" + inventory + ',"entries":[]}',
        "entries-before": '{"entries":[],' + inventory + "}",
        "repository-after": "{" + inventory + ',"repository":"example/framework"}',
        "repository-before": '{"repository":"example/framework",' + inventory + "}",
        "wrapper": '{"wrapper":[{"nested":{"key":1,"key":2}}, {' + inventory + "}]}",
        "escaped-entries": "{" + inventory + r',"entr\u0069es":[]}',
        "equal-values": '{"key":1,"key":1,' + inventory + "}",
        "duplicate-before-inventory": '{"wrapper":{"key":1,"key":2},' + inventory + "}",
        "duplicate-after-inventory": "{" + inventory + ',"wrapper":{"key":1,"key":2}}',
    }
    if case in ("path", "oid"):
        # Duplicate fields are invalid even when the surviving list is still bulk.
        items = [
            '{"path":"x/' + str(i) + '","oid":"' + f"{i:040x}" + '",'
            + json.dumps(case) + ':' + json.dumps("repeated" if case == "path" else "a" * 40) + "}"
            for i in range(120)
        ]
        text = '{"repository":"outside/private-consumer","entries":[' + ",".join(items) + "]}"
    else:
        text = texts[case]
    raw = text.encode(encoding)
    path = tmp_path / "duplicate.json"
    path.write_bytes(raw)
    for result in (assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY]),
                   assess_path(path, expected_repository_identities=[EXPECTED_REPOSITORY])):
        assert result.status == STATUS_UNREADABLE
        assert result.reason == "json_unreadable:DuplicateKey"
        assert result.findings == ()


def test_strict_duplicate_never_retries_jsonc(monkeypatch) -> None:
    def unexpected_retry(_text):
        pytest.fail("strict duplicate must not enter JSONC")

    monkeypatch.setattr(f"{GUARD}._jsonc_text", unexpected_retry)
    for allow_jsonc in (False, True):
        with pytest.raises(ValueError, match="^json_unreadable:DuplicateKey$"):
            decode_json_bytes(b'{"key":1,"key":1}', allow_jsonc=allow_jsonc)


@pytest.mark.parametrize("raw", [
    b'/* first syntax error */{"key":1,"key":2}',
    b'{"key":1,"key":2,}',
    b'{"prefix":/* first syntax error */0,"nested":{"key":1,"key":2}}',
])
def test_syntax_error_before_duplicate_keeps_jsonc_reason(raw: bytes) -> None:
    result = assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_UNREADABLE
    assert result.reason == "json_unreadable:JSONDecodeError"


def test_completed_duplicate_before_later_syntax_error_is_not_retried() -> None:
    result = assess_bytes(b'{"nested":{"key":1,"key":2},"later":}',
                          expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_UNREADABLE
    assert result.reason == "json_unreadable:DuplicateKey"


@pytest.mark.parametrize("repository,status,reason", [
    (EXPECTED_REPOSITORY, STATUS_PASS, "only_expected_repository_bulk_inventories_detected"),
    ("outside/private-consumer", STATUS_BLOCKED, "external_bulk_tree_inventory_detected"),
    (None, STATUS_UNATTRIBUTED_BULK_INVENTORY, "unattributed_bulk_tree_inventory_detected"),
])
def test_distinct_objects_and_case_sensitive_keys_keep_inventory_results(repository, status, reason) -> None:
    document = {"Entries": [], "entries": _entries(120),
                "wrappers": [{"key": 1}, {"key": 2}]}
    if repository is not None:
        document["repository"] = repository
    result = assess_bytes(json.dumps(document).encode(), expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == status
    assert result.reason == reason
    assert len(result.findings) == 1
    assert result.findings[0].distinct_entry_count == 120
    assert result == assess_document(document, expected_repository_identities=[EXPECTED_REPOSITORY])


@pytest.mark.parametrize("field", ["schema", "repository_identities", "nested"])
def test_duplicate_identity_config_fails_closed(tmp_path: Path, capsys, field: str) -> None:
    text = ('{"schema":"external-tree-inventory-guard-identities.v1",'
            '"repository_identities":["example/framework"]')
    extra = {
        "schema": ',"schema":"external-tree-inventory-guard-identities.v1"',
        "repository_identities": ',"repository_identities":["example/framework"]',
        "nested": ',"metadata":{"key":1,"key":1}',
    }
    config = tmp_path / "identities.json"
    config.write_bytes((text + extra[field] + "}").encode())
    with pytest.raises(IdentityConfigError, match="json_unreadable:DuplicateKey"):
        load_repository_identities(config, repository_root=tmp_path)
    candidate = tmp_path / "safe.json"
    candidate.write_bytes(b"{}")
    assert main([str(candidate), "--identity-config", str(config)]) == 4
    assert "json_unreadable:DuplicateKey" in capsys.readouterr().err


@pytest.mark.parametrize("old_ref", ["new", "existing"])
def test_strict_duplicate_inventory_deleted_before_tip_still_blocks(tmp_path: Path, old_ref: str) -> None:
    repo = _repository(tmp_path)
    old = ZERO_OID if old_ref == "new" else _git(repo, "rev-parse", "HEAD")
    raw = _inventory_bytes()[:-1] + b',"entries":[]}'
    _commit_bytes(repo, "inventory.json", raw, "add duplicate inventory")
    oid = _git(repo, "rev-parse", "HEAD:inventory.json")
    _git(repo, "rm", "inventory.json")
    _git(repo, "commit", "-m", "delete inventory")
    scan = _scan(repo, old, _git(repo, "rev-parse", "HEAD"))
    assert scan.json_blob_count == 1
    assert scan.assessments[0].oid == oid
    assert scan.assessments[0].result.status == STATUS_UNREADABLE
    assert scan.assessments[0].result.reason == "json_unreadable:DuplicateKey"


@pytest.mark.parametrize("text", [
    '{"repository":"outside/private-consumer","repository":"example/framework","entries":ENTRIES}',
    '{"wrapper":{"entries":ENTRIES,"entries":[]}}',
    r'{"wrapper":[{"key":1,"\u006bey":2}]}',
])
def test_jsonc_duplicate_keys_fail_closed_in_pre_push(tmp_path: Path, text: str) -> None:
    strict = text.replace("ENTRIES", json.dumps(_entries(120))).encode()
    strict_result = assess_bytes(strict, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert strict_result.status == STATUS_UNREADABLE
    assert strict_result.reason == "json_unreadable:DuplicateKey"
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "duplicate.json", b"/* metadata */" + strict, "duplicate JSONC keys")
    result = _scan(repo, old, tip)
    assert result.json_blob_count == 1
    assert result.assessments[0].result.status == STATUS_UNREADABLE
    assert result.assessments[0].result.reason == "json_unreadable:JSONDecodeError"


@pytest.mark.parametrize("failure", ["parse-depth", "classification-depth", "integer"])
def test_jsonc_resource_errors_are_unreadable(tmp_path: Path, monkeypatch, failure: str) -> None:
    if failure == "integer":
        if not sys.get_int_max_str_digits():
            pytest.skip("integer conversion limit disabled")
        strict = b'{"number":' + b"1" * (sys.get_int_max_str_digits() + 1) + b"}"
        with pytest.raises(ValueError) as error:
            json.loads(strict)
        strict_result = assess_bytes(strict, expected_repository_identities=[EXPECTED_REPOSITORY])
        assert strict_result.status == STATUS_UNREADABLE
        assert strict_result.reason == str(error.value)
    else:
        if failure == "parse-depth":
            depth = sys.getrecursionlimit() * 10
            strict = b"[" * depth + b"0" + b"]" * depth
            with pytest.raises(RecursionError):
                json.loads(strict)
        else:
            # Python 3.11's parser can hit the limit before the classifier does,
            # so no input reaches this state on every version. Inject it instead.
            strict = b'{"repository":"example/framework"}'

            def classification_recursion(*_args, **_kwargs):
                raise RecursionError("classification")

            monkeypatch.setattr(f"{GUARD}.assess_document", classification_recursion)
    # Strict JSON keeps its pre-existing error behavior.
    if failure != "integer":
        with pytest.raises(RecursionError):
            assess_bytes(strict, expected_repository_identities=[EXPECTED_REPOSITORY])
    raw = b"/* metadata */" + strict
    candidate = tmp_path / "resource.json"
    candidate.write_bytes(raw)
    for result in (assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY]),
                   assess_path(candidate, expected_repository_identities=[EXPECTED_REPOSITORY])):
        assert result.status == STATUS_UNREADABLE
        assert result.reason == "json_unreadable:JSONDecodeError"
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "resource.json", raw, "JSONC resource failure")
    result = _scan(repo, old, tip)
    assert result.assessments[0].result.status == STATUS_UNREADABLE
    assert result.assessments[0].result.reason == "json_unreadable:JSONDecodeError"


@pytest.mark.parametrize("raw", [b"/*" + b" /*" * 1_000_000 + b" */{}",
                                 b"//" + b"/" * 3_000_000 + b"\n{}",
                                 b"/*" + b"\\u002f" * 500_000 + b" */{}"],
                         ids=["many-openers", "many-slashes", "many-unicode-escapes"])
def test_jsonc_large_comment_scan_finishes(tmp_path: Path, raw: bytes) -> None:
    import sys

    candidate = tmp_path / "large.json"
    candidate.write_bytes(raw)
    result = subprocess.run([sys.executable, "-m", "governance_tools.external_tree_inventory_guard",
        str(candidate), "--repository-id", EXPECTED_REPOSITORY],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


def test_cli_returns_exit_3_for_unattributed_bulk_inventory(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    candidate = tmp_path / "unattributed-inventory.json"
    candidate.write_text(json.dumps({"entries": _entries(120)}), encoding="utf-8")

    exit_code = main([str(candidate), "--repository-id", EXPECTED_REPOSITORY, "--format", "json"])
    output = json.loads(capsys.readouterr().out)

    assert exit_code == 3
    assert output[0]["status"] == STATUS_UNATTRIBUTED_BULK_INVENTORY
    assert output[0]["reason"] == "unattributed_bulk_tree_inventory_detected"


def test_cli_multi_file_exit_priority(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unreadable = tmp_path / "unreadable.json"
    unattributed = tmp_path / "unattributed.json"
    blocked = tmp_path / "blocked.json"
    unreadable.write_text("{not-json", encoding="utf-8")
    unattributed.write_text(json.dumps({"entries": _entries(120)}), encoding="utf-8")
    blocked.write_text(
        json.dumps({"repository": "outside/private-consumer", "entries": _entries(120)}),
        encoding="utf-8",
    )

    common_args = ["--repository-id", EXPECTED_REPOSITORY, "--format", "json"]
    assert main([str(unreadable), str(unattributed), str(blocked), *common_args]) == 1
    capsys.readouterr()
    assert main([str(unreadable), str(unattributed), *common_args]) == 3
    capsys.readouterr()
    assert main([str(unreadable), *common_args]) == 2


def test_utf8_bom_external_bulk_inventory_is_blocked(tmp_path: Path) -> None:
    candidate = tmp_path / "bom-inventory.json"
    payload = {
        "repository": "outside/private-consumer",
        "entries": _entries(120),
    }
    candidate.write_bytes(json.dumps(payload).encode("utf-8-sig"))

    result = assess_path(
        candidate,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_BLOCKED
    assert result.reason == "external_bulk_tree_inventory_detected"
    assert result.findings[0].distinct_entry_count == 120


@pytest.mark.parametrize(
    ("bom", "encoding"),
    (
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ),
)
def test_utf16_bom_external_bulk_inventory_is_blocked(
    tmp_path: Path,
    bom: bytes,
    encoding: str,
) -> None:
    candidate = tmp_path / f"bom-inventory-{encoding}.json"
    payload = {
        "repository": "outside/private-consumer",
        "entries": _entries(120),
    }
    candidate.write_bytes(bom + json.dumps(payload).encode(encoding))

    result = assess_path(
        candidate,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert result.status == STATUS_BLOCKED
    assert result.reason == "external_bulk_tree_inventory_detected"
    assert result.findings[0].distinct_entry_count == 120


def test_entry_threshold_must_be_positive() -> None:
    with pytest.raises(ValueError, match="entry_threshold must be at least 1"):
        assess_document(
            {"entries": []},
            expected_repository_identities=[EXPECTED_REPOSITORY],
            entry_threshold=0,
        )


@pytest.mark.parametrize(
    "raw",
    [
        codecs.BOM_UTF8 + _inventory_bytes(),
        codecs.BOM_UTF16_LE + _inventory_bytes().decode("utf-8").encode("utf-16-le"),
        codecs.BOM_UTF16_BE + _inventory_bytes().decode("utf-8").encode("utf-16-be"),
    ],
    ids=["utf8-bom", "utf16-le", "utf16-be"],
)
def test_assess_bytes_blocks_supported_encoded_inventory(raw: bytes) -> None:
    result = assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_BLOCKED


def test_assess_bytes_classifies_utf32_as_unreadable() -> None:
    raw = codecs.BOM_UTF32_LE + _inventory_bytes().decode("utf-8").encode("utf-32-le")
    result = assess_bytes(raw, expected_repository_identities=[EXPECTED_REPOSITORY])
    assert result.status == STATUS_UNREADABLE
    assert result.reason == "json_unreadable:UnsupportedEncoding:utf-32"


def test_shared_identity_config_resolves_repository_root_token(tmp_path: Path) -> None:
    config = tmp_path / "identities.json"
    config.write_text(
        json.dumps(
            {
                "schema": "external-tree-inventory-guard-identities.v1",
                "repository_identities": [EXPECTED_REPOSITORY, "@repository-root"],
            }
        ),
        encoding="utf-8",
    )

    identities = load_repository_identities(config, repository_root=tmp_path)

    assert identities == (EXPECTED_REPOSITORY, str(tmp_path.resolve()))


@pytest.mark.parametrize(
    "remote_identity",
    (
        "git@github.com:example/framework.git",
        "git@gitlab.com:example/framework.git",
    ),
)
def test_scp_like_remote_identity_matches_owner_repository(
    remote_identity: str,
) -> None:
    result = assess_document(
        {"repository": "example/framework", "entries": _entries(120)},
        expected_repository_identities=[remote_identity],
    )

    assert result.status == STATUS_PASS
    assert result.reason == "only_expected_repository_bulk_inventories_detected"


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"schema": "wrong", "repository_identities": [EXPECTED_REPOSITORY]},
        {"schema": "external-tree-inventory-guard-identities.v1", "repository_identities": []},
    ],
)
def test_shared_identity_config_fails_closed_when_invalid(
    tmp_path: Path, document: dict[str, object]
) -> None:
    config = tmp_path / "identities.json"
    config.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(IdentityConfigError):
        load_repository_identities(config, repository_root=tmp_path)


def test_pre_push_update_parser_rejects_malformed_input() -> None:
    with pytest.raises(PrePushScanError, match="expected four fields"):
        parse_pre_push_updates(io.StringIO("refs/heads/main only-two\n"))


def test_existing_ref_scans_intermediate_blob_deleted_before_tip(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    baseline = _git(repo, "rev-parse", "HEAD")
    _commit_bytes(repo, "evidence/leak.json", _inventory_bytes(), "add inventory")
    (repo / "evidence" / "leak.json").unlink()
    _git(repo, "add", "-u")
    _git(repo, "commit", "-m", "remove inventory")
    tip = _git(repo, "rev-parse", "HEAD")

    scan = _scan(repo, baseline, tip)

    assert scan.json_blob_count == 1
    assert scan.assessments[0].path == "evidence/leak.json"
    assert scan.assessments[0].result.status == STATUS_BLOCKED


@pytest.mark.parametrize("old_oid", [ZERO_OID, None])
def test_new_and_existing_ref_inventory_are_blocked(tmp_path: Path, old_oid: str | None) -> None:
    repo = _repository(tmp_path)
    baseline = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "inventory.json", _inventory_bytes(), "inventory")

    scan = _scan(repo, old_oid or baseline, tip)

    assert scan.assessments[-1].result.status == STATUS_BLOCKED


def test_force_push_and_multi_ref_union_deduplicate_json_blob(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    baseline = _git(repo, "rev-parse", "HEAD")
    old = _commit_bytes(repo, "old.json", b'{"old": true}\n', "old branch")
    _git(repo, "reset", "--hard", baseline)
    tip = _commit_bytes(repo, "inventory.json", _inventory_bytes(), "replacement branch")
    updates = (
        PrePushUpdate("refs/heads/a", tip, "refs/heads/a", old),
        PrePushUpdate("refs/heads/b", tip, "refs/heads/b", old),
    )

    scan = scan_pre_push_updates(
        repo,
        updates,
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )

    assert scan.update_count == 2
    assert scan.json_blob_count == 1
    assert scan.assessments[0].result.status == STATUS_BLOCKED


def test_rev_list_failure_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "safe.json", b'{"safe": true}\n', "safe")
    original_run = subprocess.run

    def failing_rev_list(command, *args, **kwargs):
        if "rev-list" in command:
            return subprocess.CompletedProcess(command, 9, stdout=b"", stderr=b"broken")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(
        "governance_tools.external_tree_inventory_guard.subprocess.run",
        failing_rev_list,
    )

    with pytest.raises(PrePushScanError, match="git rev-list failed"):
        _scan(repo, old, tip)


def test_cat_file_failure_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "safe.json", b'{"safe": true}\n', "safe")

    class FailedBatch:
        returncode = 9

        def communicate(self, _query: bytes) -> tuple[bytes, bytes]:
            return b"", b"broken"

    original_popen = subprocess.Popen

    def fail_only_batch(command, *args, **kwargs):
        if "--batch" in command:
            return FailedBatch()
        return original_popen(command, *args, **kwargs)

    monkeypatch.setattr(
        "governance_tools.external_tree_inventory_guard.subprocess.Popen",
        fail_only_batch,
    )

    with pytest.raises(PrePushScanError, match="git cat-file --batch failed"):
        _scan(repo, old, tip)


def test_delete_only_update_scans_no_objects(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    scan = _scan(repo, old, ZERO_OID)
    assert scan.json_blob_count == 0
    assert scan.assessments == ()


def test_missing_remote_old_oid_fails_closed_with_fetch_guidance(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    tip = _git(repo, "rev-parse", "HEAD")
    missing = "f" * 40
    with pytest.raises(PrePushScanError, match="run git fetch before pushing"):
        _scan(repo, missing, tip)


def test_non_json_is_ignored_and_safe_json_passes(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    (repo / "inventory.txt").write_bytes(_inventory_bytes())
    (repo / "safe.json").write_text('{"ok": true}\n', encoding="utf-8")
    _git(repo, "add", "inventory.txt", "safe.json")
    _git(repo, "commit", "-m", "safe")
    tip = _git(repo, "rev-parse", "HEAD")

    scan = _scan(repo, old, tip)

    assert scan.json_blob_count == 1
    assert scan.assessments[0].path == "safe.json"
    assert scan.assessments[0].result.status == STATUS_PASS


def test_scanner_reads_committed_blob_not_working_tree(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "inventory.json", _inventory_bytes(), "inventory")
    (repo / "inventory.json").write_text('{"safe": true}\n', encoding="utf-8")

    scan = _scan(repo, old, tip)

    assert scan.assessments[0].result.status == STATUS_BLOCKED


def test_scanner_uses_one_cat_file_batch_and_never_materializes_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "inventory.json", _inventory_bytes(), "inventory")
    original_popen = subprocess.Popen
    calls: list[list[str]] = []

    def recording_popen(command, *args, **kwargs):
        calls.append(list(command))
        return original_popen(command, *args, **kwargs)

    monkeypatch.setattr(
        "governance_tools.external_tree_inventory_guard.subprocess.Popen",
        recording_popen,
    )
    monkeypatch.setattr(Path, "write_bytes", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("materialized")))

    scan = _scan(repo, old, tip)

    assert scan.assessments[0].result.status == STATUS_BLOCKED
    assert [command for command in calls if "--batch" in command] == [
        ["git", "--no-replace-objects", "-C", str(repo), "cat-file", "--batch"]
    ]


def test_json_named_tree_is_rejected_as_unsupported_object(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    (repo / "folder.json").mkdir()
    (repo / "folder.json" / "item.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "folder.json/item.txt")
    _git(repo, "commit", "-m", "json named tree")
    tip = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(PrePushScanError, match="unsupported Git object type tree"):
        _scan(repo, old, tip)


GUARD = "governance_tools.external_tree_inventory_guard"
NEWLINE_JSON = "prefix\nleak.json"


def _force_git_version(monkeypatch: pytest.MonkeyPatch, version: tuple[int, int, int]) -> None:
    monkeypatch.setattr(f"{GUARD}._git_version", lambda: version)


def _mktree(repo: Path, files: dict[bytes, str]) -> str:
    """Build nested trees from {b"dir/name": blob}; one mktree call per directory."""
    here: dict[bytes, str] = {}
    below: dict[bytes, dict[bytes, str]] = {}
    for path, blob in files.items():
        head, slash, rest = path.partition(b"/")
        if slash:
            below.setdefault(head, {})[rest] = blob
        else:
            here[head] = blob
    records = [b"100644 blob " + blob.encode("ascii") + b"\t" + name for name, blob in here.items()]
    records += [b"040000 tree " + _mktree(repo, sub).encode("ascii") + b"\t" + name
                for name, sub in below.items()]
    return _git(repo, "mktree", "-z", input_bytes=b"".join(r + b"\0" for r in records))


def _commit_tree(repo: Path, parent: str, entries: list[tuple[str, str]], message: str) -> str:
    """Commit (path, blob) pairs on top of parent via plumbing.

    ``git mktree -z`` accepts names Git for Windows refuses in the index, such
    as a path containing a newline, so the fixture works on every platform.
    """
    files: dict[bytes, str] = {}
    listing = subprocess.run(["git", "ls-tree", "-r", "-z", parent], cwd=repo,
                             stdout=subprocess.PIPE, check=True).stdout
    for record in listing.split(b"\0"):
        if record:
            meta, _, name = record.partition(b"\t")
            files[name] = meta.split()[2].decode("ascii")
    for path, blob in entries:
        files[path.encode("utf-8")] = blob
    return _git(repo, "commit-tree", _mktree(repo, files), "-p", parent, "-m", message)


def _blob(repo: Path, raw: bytes) -> str:
    return _git(repo, "hash-object", "-w", "--stdin", input_bytes=raw)


def _candidates(repo: Path, old: str, new: str) -> dict[str, set[str]]:
    from governance_tools.external_tree_inventory_guard import _enumerate_json_blob_candidates

    return _enumerate_json_blob_candidates(
        repo, [PrePushUpdate("refs/heads/x", new, "refs/heads/x", old)])


@pytest.fixture
def awkward_paths(tmp_path: Path) -> tuple[Path, str, str, dict[str, str]]:
    """A push range with a newline-named JSON, a spaced JSON, and one blob at two paths."""
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    blobs = {
        NEWLINE_JSON: _blob(repo, b'{"leak": 1}\n'),
        "dir with space/b c.json": _blob(repo, b'{"spaced": 1}\n'),
        "a/b.json": _blob(repo, b'{"shared": 1}\n'),
    }
    first = _commit_tree(repo, old, [(NEWLINE_JSON, blobs[NEWLINE_JSON]),
                                     ("dir with space/b c.json", blobs["dir with space/b c.json"])],
                         "awkward names")
    second = _commit_tree(repo, first, [("a/b.json", blobs["a/b.json"]),
                                        ("copy/b.txt", blobs["a/b.json"])], "same blob twice")
    return repo, old, second, blobs


@pytest.mark.parametrize("version", [(2, 43, 0), (2, 47, 3)])
def test_compat_path_finds_newline_named_json(
    awkward_paths, monkeypatch: pytest.MonkeyPatch, version
) -> None:
    """Review on #228: newline-delimited rev-list output reports this blob as
    'prefix' and the .json is lost; the compat path must still find it."""
    repo, old, new, blobs = awkward_paths
    _force_git_version(monkeypatch, version)
    found = _candidates(repo, old, new)
    assert found[blobs[NEWLINE_JSON]] == {NEWLINE_JSON}
    assert found[blobs["dir with space/b c.json"]] == {"dir with space/b c.json"}
    assert found[blobs["a/b.json"]] == {"a/b.json"}


def _skip_unless_real_git_supports_rev_list_z() -> None:
    """Forcing the -z path is only meaningful on a git that honours -z; an older
    git ignores it and the guard (correctly) refuses the non-NUL output."""
    from governance_tools.external_tree_inventory_guard import _MIN_REV_LIST_Z, _git_version

    if _git_version() < _MIN_REV_LIST_Z:
        pytest.skip("installed git < 2.50 ignores rev-list -z; the -z path cannot run here")


def test_compat_path_covers_everything_the_nul_path_finds(
    awkward_paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skip_unless_real_git_supports_rev_list_z()
    repo, old, new, _blobs = awkward_paths
    _force_git_version(monkeypatch, (2, 50, 0))
    nul = _candidates(repo, old, new)
    _force_git_version(monkeypatch, (2, 47, 3))
    compat = _candidates(repo, old, new)
    assert nul  # this checkout's git is >= 2.50, so the -z path is real here
    for oid, names in nul.items():
        assert names <= compat.get(oid, set())


def test_newline_named_json_is_scanned_end_to_end_on_compat_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    blob = _blob(repo, _inventory_bytes())
    new = _commit_tree(repo, old, [(NEWLINE_JSON, blob)], "hidden inventory")
    _force_git_version(monkeypatch, (2, 43, 0))
    result = _scan(repo, old, new)
    assert result.json_blob_count == 1
    assert result.assessments[0].path == NEWLINE_JSON
    assert result.assessments[0].result.status == STATUS_BLOCKED


def test_old_git_never_uses_rev_list_z(awkward_paths, monkeypatch: pytest.MonkeyPatch) -> None:
    """Dispatch is by version, not by guessing from the output format."""
    repo, old, new, _blobs = awkward_paths
    _force_git_version(monkeypatch, (2, 43, 0))
    seen: list[list[str]] = []
    original_run = subprocess.run

    def spy(command, *args, **kwargs):
        if isinstance(command, list):
            seen.append([str(part) for part in command])
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(f"{GUARD}.subprocess.run", spy)
    _candidates(repo, old, new)
    rev_lists = [cmd for cmd in seen if "rev-list" in cmd]
    assert rev_lists and all("-z" not in cmd for cmd in rev_lists)


def test_nul_path_refuses_output_without_nul(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A git that claims >= 2.50 but ignores -z must not be parsed any other way."""
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "data/a.json", b'{"safe": true}\n', "safe")
    blob = _git(repo, "rev-parse", f"{tip}:data/a.json")
    _force_git_version(monkeypatch, (2, 50, 0))
    original_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        if isinstance(command, list) and "rev-list" in command:
            return subprocess.CompletedProcess(command, 0, stdout=f"{tip}\n{blob} data/a.json\n".encode(),
                                               stderr=b"")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(f"{GUARD}.subprocess.run", fake_run)
    with pytest.raises(PrePushScanError, match="not NUL-delimited"):
        _candidates(repo, old, tip)


@pytest.mark.parametrize("with_z", [b"zzzz\0", b"path=orphan.json\0", b"\xff\xfe\0"])
def test_malformed_nul_rev_list_output_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_z: bytes
) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "data/a.json", b'{"safe": true}\n', "safe")
    _force_git_version(monkeypatch, (2, 50, 0))
    original_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        if isinstance(command, list) and "rev-list" in command:
            return subprocess.CompletedProcess(command, 0, stdout=with_z, stderr=b"")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(f"{GUARD}.subprocess.run", fake_run)
    with pytest.raises(PrePushScanError, match="git rev-list emitted"):
        _candidates(repo, old, tip)


@pytest.mark.parametrize(("limit", "diagnostic"), [
    ("_COMPAT_MAX_TREE_PATHS", "tree-path budget"),
    ("_COMPAT_MAX_TREE_BYTES", "tree-data budget"),
])
def test_compat_path_refuses_to_scan_part_of_a_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, diagnostic: str,
) -> None:
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    tip = _commit_bytes(repo, "deep/file.json", b"{}", "new tree")
    _force_git_version(monkeypatch, (2, 43, 0))
    monkeypatch.setattr(f"{GUARD}.{limit}", 1)
    with pytest.raises(PrePushScanError, match=diagnostic + ".*refusing a partial scan"):
        _candidates(repo, old, tip)


def test_compat_path_keeps_root_merge_and_subtree_alias_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from governance_tools import external_tree_inventory_guard as guard

    repo = _repository(tmp_path)
    root_blob = _blob(repo, b'{"root": true}')
    shared_blob = _blob(repo, b'{"shared": true}')
    side_blob = _blob(repo, b'{"side": true}')
    merge_blob = _blob(repo, b'{"merged": true}')
    directory_blob = _blob(repo, b"directory entry")
    root = _git(repo, "commit-tree", _mktree(repo, {
        b"root-only.json": root_blob, b"a/shared.JsOn": shared_blob,
    }), "-m", "independent root")
    left = _git(repo, "commit-tree", _mktree(repo, {
        b"a/shared.JsOn": shared_blob, b"plain.txt": root_blob,
    }), "-p", root, "-m", "left")
    right = _git(repo, "commit-tree", _mktree(repo, {
        b"a/shared.JsOn": shared_blob, b"side-only.json": side_blob,
    }), "-p", root, "-m", "right")
    merge = _git(repo, "commit-tree", _mktree(repo, {
        b"a/shared.JsOn": shared_blob,
        b"alias\twith space/shared.JsOn": shared_blob,
        b"merge\nonly.json": merge_blob,
        b"directory.json/entry": directory_blob,
    }), "-p", left, "-p", right, "-m", "merge-only entries")

    shared_tree = _git(repo, "rev-parse", f"{root}:a")
    assert _git(repo, "rev-parse", f"{merge}:a") == shared_tree
    directory_tree = _git(repo, "rev-parse", f"{merge}:directory.json")
    reads = []
    read_tree = guard._read_compat_tree

    def record_tree(stdin, stdout, oid, bytes_left, remote_ref):
        reads.append(oid)
        return read_tree(stdin, stdout, oid, bytes_left, remote_ref)

    _force_git_version(monkeypatch, (2, 43, 0))
    monkeypatch.setattr(guard, "_read_compat_tree", record_tree)
    found = _candidates(repo, ZERO_OID, merge)
    assert found == {
        root_blob: {"root-only.json"},
        shared_blob: {"a/shared.JsOn", "alias\twith space/shared.JsOn"},
        side_blob: {"side-only.json"},
        merge_blob: {"merge\nonly.json"},
        directory_tree: {"directory.json"},
    }
    # The same subtree is present at a/ throughout history and once at a
    # different prefix. Attribution must read it exactly once at each prefix.
    assert reads.count(shared_tree) == 2
    assert _candidates(repo, root, merge) == {
        side_blob: {"side-only.json"},
        merge_blob: {"merge\nonly.json"},
        directory_tree: {"directory.json"},
    }


@pytest.mark.parametrize(("record", "diagnostic"), [
    (b"a" * 40 + b" missing\n", "could not verify tree"),
    (b"a" * 40 + b" blob 0\n\n", "could not verify tree"),
    (b"a" * 40 + b" tree 5\nabc", "returned a truncated tree"),
])
def test_compat_batch_refuses_missing_wrong_type_and_truncated_trees(
    record: bytes, diagnostic: str,
) -> None:
    from io import BytesIO

    from governance_tools.external_tree_inventory_guard import _read_compat_tree

    with pytest.raises(PrePushScanError, match=diagnostic):
        _read_compat_tree(BytesIO(), BytesIO(record), "a" * 40, 1024, "refs/heads/new")


def test_compat_path_scans_many_commits_that_share_one_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from governance_tools import external_tree_inventory_guard as guard

    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    update_count = 5001
    commits = []
    identity = "Guard Fixture <guard@example.invalid> 1700000000 +0000"
    for number in range(1, update_count + 1):
        parent = old if number == 1 else f":{number - 1}"
        change = "M 100644 inline new.json\ndata 2\n{}\n" if number == 1 else ""
        commits.append(
            f"commit refs/heads/large-history\nmark :{number}\ncommitter {identity}\n"
            f"data 1\nx\nfrom {parent}\n{change}\n")
    _git(repo, "fast-import", "--quiet", input_bytes=("".join(commits) + "done\n").encode("ascii"))
    tip = _git(repo, "rev-parse", "refs/heads/large-history")
    assert int(_git(repo, "rev-list", "--count", f"{old}..{tip}")) == update_count
    oid = _git(repo, "rev-parse", f"{tip}:new.json")
    _force_git_version(monkeypatch, (2, 43, 0))
    monkeypatch.setattr(guard, "_COMPAT_MAX_TREE_PATHS", 1)
    assert _candidates(repo, old, tip) == {oid: {"new.json"}}


def test_compat_path_fails_closed_when_a_new_blob_has_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ref pointing straight at a blob has no commit tree to name it."""
    repo = _repository(tmp_path)
    blob = _blob(repo, _inventory_bytes())
    _force_git_version(monkeypatch, (2, 43, 0))
    with pytest.raises(PrePushScanError):
        _candidates(repo, ZERO_OID, blob)


def test_git_version_parses_vendor_suffixes(monkeypatch: pytest.MonkeyPatch) -> None:
    from governance_tools.external_tree_inventory_guard import _git_version

    original_run = subprocess.run

    def fake_run(command, *args, **kwargs):
        if command == ["git", "--version"]:
            return subprocess.CompletedProcess(command, 0, stdout=b"git version 2.50.0.windows.1\n",
                                               stderr=b"")
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(f"{GUARD}.subprocess.run", fake_run)
    assert _git_version() == (2, 50, 0)


# Review on #228 (P1): remote-tracking refs are not proof of what the push
# destination holds.  New refs are scanned in full, whatever the tracking refs say.

@pytest.mark.parametrize("version", [(2, 43, 0), (2, 50, 0)])
def test_new_ref_scan_ignores_tracking_refs_of_a_different_push_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version
) -> None:
    if version >= (2, 50, 0):
        _skip_unless_real_git_supports_rev_list_z()
    repo = _repository(tmp_path)
    tip = _commit_bytes(repo, "data/inventory.json", _inventory_bytes(), "inventory")
    # origin fetches from A (whose tracking ref already contains the blob)
    # but pushes to an empty B.
    _git(repo, "remote", "add", "origin", "https://example.invalid/A.git")
    _git(repo, "remote", "set-url", "--push", "origin", "https://example.invalid/B.git")
    _git(repo, "update-ref", "refs/remotes/origin/main", tip)
    _force_git_version(monkeypatch, version)
    result = scan_pre_push_updates(
        repo, (PrePushUpdate("refs/heads/new", tip, "refs/heads/new", ZERO_OID),),
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )
    assert [a.result.status for a in result.assessments] == [STATUS_BLOCKED]


def test_new_ref_scan_ignores_stale_tracking_refs(tmp_path: Path) -> None:
    repo = _repository(tmp_path)
    tip = _commit_bytes(repo, "data/inventory.json", _inventory_bytes(), "inventory")
    # A tracking ref left behind after the branch was deleted upstream.
    _git(repo, "remote", "add", "origin", "https://example.invalid/A.git")
    _git(repo, "update-ref", "refs/remotes/origin/deleted-upstream", tip)
    result = scan_pre_push_updates(
        repo, (PrePushUpdate("refs/heads/new", tip, "refs/heads/new", ZERO_OID),),
        expected_repository_identities=[EXPECTED_REPOSITORY],
    )
    assert [a.result.status for a in result.assessments] == [STATUS_BLOCKED]


def test_pre_push_hook_does_not_narrow_scan_by_remote_name() -> None:
    hook = (Path(__file__).resolve().parents[1] / "scripts" / "hooks" / "pre-push").read_text(
        encoding="utf-8")
    assert "--published-remote" not in hook
    assert "--remotes=" not in hook


@pytest.mark.parametrize("version", [(2, 43, 0), (2, 50, 0)])
def test_jsonc_inventory_deleted_before_tip_still_blocks(tmp_path: Path, monkeypatch, version) -> None:
    if version >= (2, 50, 0):
        _skip_unless_real_git_supports_rev_list_z()
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    _commit_bytes(repo, "inventory.json", b"/* metadata */" + _inventory_bytes(), "JSONC inventory")
    _git(repo, "rm", "inventory.json")
    _git(repo, "commit", "-m", "remove inventory")
    _force_git_version(monkeypatch, version)
    result = _scan(repo, old, _git(repo, "rev-parse", "HEAD"))
    assert [item.result.status for item in result.assessments] == [STATUS_BLOCKED]


def test_installed_git_finds_newline_named_json_without_forcing_a_version(
    awkward_paths, capsys: pytest.CaptureFixture[str]
) -> None:
    """No monkeypatching: whatever git runs this test picks its own path.

    On Git >= 2.50 this exercises `rev-list -z`; on an older runner (e.g. a
    distro Git 2.43) it is the only test that runs the compat path for real.
    The chosen path is printed so CI logs show which one was exercised.
    """
    from governance_tools.external_tree_inventory_guard import _MIN_REV_LIST_Z, _git_version

    repo, old, new, blobs = awkward_paths
    version = _git_version()
    with capsys.disabled():
        print(f"\n[guard] git {'.'.join(map(str, version))} -> "
              f"{'rev-list -z' if version >= _MIN_REV_LIST_Z else 'compat tree traversal'} path")
    found = _candidates(repo, old, new)
    assert found[blobs[NEWLINE_JSON]] == {NEWLINE_JSON}
    assert found[blobs["a/b.json"]] == {"a/b.json"}


@pytest.mark.parametrize("version", [(2, 43, 0), (2, 50, 0)])
def test_json_named_tree_fails_closed_on_both_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version
) -> None:
    """Found by the real Git 2.43 CI run: the compat path only named blobs, so a
    directory called folder.json passed silently while the -z path refused it."""
    if version >= (2, 50, 0):
        _skip_unless_real_git_supports_rev_list_z()
    repo = _repository(tmp_path)
    old = _git(repo, "rev-parse", "HEAD")
    (repo / "folder.json").mkdir()
    (repo / "folder.json" / "item.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "folder.json/item.txt")
    _git(repo, "commit", "-m", "json named tree")
    tip = _git(repo, "rev-parse", "HEAD")
    _force_git_version(monkeypatch, version)
    with pytest.raises(PrePushScanError, match="unsupported Git object type tree"):
        _scan(repo, old, tip)


@pytest.mark.parametrize("version", [(2, 43, 0), (2, 50, 0)])
def test_pure_rename_to_json_directory_is_treated_alike_on_both_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version
) -> None:
    """A pure rename reuses the subtree object, so nothing named *.json is new:
    neither path scans or refuses it (parity, not an exemption of the compat path)."""
    if version >= (2, 50, 0):
        _skip_unless_real_git_supports_rev_list_z()
    repo = _repository(tmp_path)
    (repo / "folder").mkdir()
    (repo / "folder" / "item.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "folder/item.txt")
    _git(repo, "commit", "-m", "plain directory")
    old = _git(repo, "rev-parse", "HEAD")
    _git(repo, "mv", "folder", "folder.json")
    _git(repo, "commit", "-m", "rename to json")
    tip = _git(repo, "rev-parse", "HEAD")
    assert _git(repo, "rev-parse", f"{old}:folder") == _git(repo, "rev-parse", f"{tip}:folder.json")
    _force_git_version(monkeypatch, version)
    assert _scan(repo, old, tip).json_blob_count == 0

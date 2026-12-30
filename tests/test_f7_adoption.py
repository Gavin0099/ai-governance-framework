"""Product entry checks. The native process and version backend are controlled here."""
from io import BytesIO, StringIO, TextIOWrapper
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from governance_tools import f7_adoption as a
from governance_tools import f7_adoption_report as report
from governance_tools import f7_platforms as platforms

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("output_format", ["human", "json"])
@pytest.mark.parametrize("status, exit_code", [("local_only", 0), ("partial", 1)])
def test_report_output_preserves_unicode_on_legacy_redirect(monkeypatch, output_format, status, exit_code):
    path = "E:/繁中/日本語/測試‑🙂"
    result = {"status": status, "identity": {"root": path, "revision": "abc"}, "target": "abc"}
    readable = StringIO()
    monkeypatch.setattr(sys, "stdout", readable)
    assert a._emit(result, output_format) == exit_code
    expected = readable.getvalue()
    assert path in expected

    for encoding in ("cp950", "utf-8"):
        with BytesIO() as destination, TextIOWrapper(destination, encoding=encoding, newline="\n") as stream:
            monkeypatch.setattr(sys, "stdout", stream)
            assert a._emit(result, output_format) == exit_code
            stream.flush()
            assert stream.encoding == encoding
            actual = destination.getvalue().decode("utf-8")
            assert actual == expected
            if output_format == "json":
                assert json.loads(actual) == result


def test_output_does_not_swallow_a_write_error(monkeypatch):
    class FailingStream(StringIO):
        def write(self, text):
            raise OSError("cannot write output")

    monkeypatch.setattr(sys, "stdout", FailingStream())
    with pytest.raises(OSError, match="cannot write output"):
        a._emit({"status": "local_only"}, "human")


@pytest.mark.parametrize("next_write", ["continue", None, 0])
def test_legacy_binary_output_handles_short_write_and_no_progress(monkeypatch, next_write):
    delivered = bytearray()

    def write(chunk):
        if delivered and next_write != "continue":
            return next_write
        count = min(len(chunk), 7)
        delivered.extend(chunk[:count])
        return count

    def must_not_write_text(text):
        pytest.fail("Legacy fallback must write only to the binary stream")

    stream = SimpleNamespace(encoding="cp950", buffer=SimpleNamespace(write=write),
                             flush=lambda: None, write=must_not_write_text)
    monkeypatch.setattr(sys, "stdout", stream)
    result = {"status": "local_only", "identity": {"root": "E:/繁中‑🙂"}}
    expected = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    if next_write == "continue":
        assert a._emit(result, "json") == 0
        assert delivered == expected
    else:
        with pytest.raises(BlockingIOError, match="output made no progress"):
            a._emit(result, "json")
        assert delivered == expected[:7]


@pytest.fixture
def product(tmp_path, monkeypatch):
    repo = tmp_path / "test product"
    repo.mkdir()
    a._git(repo, "init", "-q")
    (repo / "contract.yaml").write_text("name: fixture")
    fw = ROOT
    rev = a._git(fw, "rev-parse", "HEAD")
    monkeypatch.setattr(a, "_identity", lambda *args: dict(
        revision=rev, root=str(repo), framework=str(fw), branch="fixture", head="product-A"))
    monkeypatch.setattr(a.infra, "probe_host", lambda *args, **kw: dict(version="2.1.335", events=None))
    monkeypatch.setattr(report.hook_host_probe, "probe_hosts", lambda **kw: {})
    monkeypatch.setattr(report.adoption_doctor, "diagnose_hooks", lambda *args, **kw: {})
    monkeypatch.setattr(a.f7, "_governance_maturity_stage", lambda *_: {})
    calls = []

    def base(**kwargs):
        action = "apply" if kwargs.get("apply") else "dry_run"
        calls.append(action)
        if action == "apply":
            (repo / "AGENTS.md").write_text("managed")
            # The simulated successful base must provide the same common hooks
            # as the real F-7 installer. Preserve real source content for re-entry.
            for name in ("pre-commit", "pre-push"):
                (repo / ".git/hooks" / name).write_bytes((ROOT / "scripts/hooks" / name).read_bytes())
        return a.f7.F7Result(True, action, str(repo), "external_contract_repo", "completed",
                             tool_provenance={"revision": rev})
    monkeypatch.setattr(a.f7, "run_f7_full_update", base)
    options = SimpleNamespace(repo=repo, framework_root=fw, submodule_path="ai-governance-framework",
                              status=False, apply=True, authorize=["claude:tool_hooks,failure_hooks"],
                              disable=[], target_ref=None, fetch_remote="origin", fetch_ref="main",
                              codex_lifecycle=False, dispatch_audit=None, format="json")
    return repo, options, calls


def test_empty_missing_and_complete_product_entry(product, capsys):
    repo, args, calls = product
    args.apply = False
    assert a.run(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["preview"]["platforms"]["claude"]["missing"] == ["failure_hooks", "tool_hooks"]
    assert not (repo / ".git/agf-adoption.json").exists()
    assert not (repo / ".claude").exists()
    args.apply = True
    assert a.run(args) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["report"]["inventory"]["configured"] == 2
    assert body["configuration"]["platforms"]["claude"]["action"] == "install"
    files = a._scope(repo, repo / ".git/hooks")
    before = a._snapshot(repo, files)
    assert a.run(args) == 0
    assert json.loads(capsys.readouterr().out)["base_reused"]
    assert calls == ["dry_run", "dry_run", "apply", "dry_run"]
    assert a._snapshot(repo, files) == before
    args.apply, args.status, args.authorize = False, True, []
    args.repo = repo / ".claude"
    assert a.run(args) == 0
    assert json.loads(capsys.readouterr().out)["configuration"]["complete"]
    assert len(calls) == 4 and a._snapshot(repo, files) == before


def test_interrupt_before_platform_then_resume(product, monkeypatch, capsys):
    repo, args, calls = product
    original = a.reconcile

    def interruption(*pos, **kw):
        if kw.get("apply"):
            raise OSError("interrupted after base")
        return original(*pos, **kw)
    monkeypatch.setattr(a, "reconcile", interruption)
    assert a.run(args) == 1
    failed = json.loads(capsys.readouterr().out)
    assert "interrupted" in failed["error"]
    assert (Path(failed["backup"]) / "before.json").exists()
    assert not (repo / ".git/agf-adoption.lock").exists()
    monkeypatch.setattr(a, "reconcile", original)
    assert a.run(args) == 0
    assert calls.count("apply") == 1
    assert "PostToolUseFailure" in (repo / ".claude/settings.json").read_text()


def test_untrusted_existing_hook_prevents_writes(product, capsys):
    repo, args, calls = product
    hook = repo / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("owned elsewhere")
    assert a.run(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert "pre-commit" in result["error"]
    assert hook.read_text() == "owned elsewhere" and "apply" not in calls


def test_two_updates_cannot_enter_together(product, capsys):
    repo, args, calls = product
    with a._exclusive(repo / ".git"):
        assert a.run(args) == 1
        assert "Concurrent" in json.loads(capsys.readouterr().out)["error"]
        assert (repo / ".git/agf-adoption.lock").exists()
    assert "apply" not in calls


def test_disable_no_authority_and_missing_config_do_not_converge(product, capsys):
    repo, args, _ = product
    args.disable = ["claude:failure_hooks"]
    assert a.run(args) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "incomplete"
    # A disabled event cannot block the independently approved tool hooks.
    path = repo / ".claude/settings.json"
    before = path.read_bytes()
    assert set(json.loads(before)["hooks"]) == {"PreToolUse", "PostToolUse"}
    args.authorize, args.disable = [], []
    assert a.run(args) == 1
    assert json.loads(capsys.readouterr().out)["write_targets"] == {}
    assert path.read_bytes() == before


def test_drift_after_preview_preserves_other_writer(product, monkeypatch, capsys):
    repo, args, calls = product
    original = a.f7.run_f7_full_update

    def race(**kwargs):
        result = original(**kwargs)
        (repo / "CLAUDE.md").write_text("edited in parallel")
        return result
    monkeypatch.setattr(a.f7, "run_f7_full_update", race)
    assert a.run(args) == 1
    assert "changed" in json.loads(capsys.readouterr().out)["error"]
    assert (repo / "CLAUDE.md").read_text() == "edited in parallel" and "apply" not in calls


def test_target_removal_from_status_never_replays_writes(product, capsys):
    repo, args, calls = product
    assert a.run(args) == 0
    capsys.readouterr()
    config = repo / ".claude/settings.json"
    config.write_text("{}")
    args.status, args.apply, args.authorize = True, False, []
    assert a.run(args) == 0
    assert json.loads(capsys.readouterr().out)["report"]["inventory"]["gaps"] == 2
    assert config.read_text() == "{}" and calls.count("apply") == 1


def test_duplicate_registration_and_uninitialized_target_do_not_guess(product):
    repo, args, _ = product
    modules = repo / ".gitmodules"
    one = '[submodule "agf"]\n path = extra/ai-governance-framework\n url = https://github.com/Gavin0099/ai-governance-framework.git\n'
    modules.write_text(one)
    assert a.f7.classify_repo(repo) == "submodule_consumer"
    with pytest.raises(a.backend.SubmoduleUpdateError, match="not an initialized"):
        a._locate(args)
    modules.write_text(one + one.replace('agf"', 'other"').replace("extra/", "alt/"))
    with pytest.raises(ValueError, match="Ambiguous"):
        a._locate(args)


@pytest.mark.parametrize("key", ["root", "head", "framework", "branch", "revision", "hooks", "gitlink"])
def test_reuse_requires_same_worktree_and_checked_inputs(key):
    values = dict(root="a", head="b", framework="c", branch="d", revision="e", hooks="f", gitlink="g")
    state = {"identity": values, "base_ok": True, "base_files": {"AGENTS.md": "bytes"}}
    assert not a._matches_base(state, {**values, key:"other"}, state["base_files"], "e")
    assert not a._matches_base(state, values, {"AGENTS.md": "stale"}, "e")


def test_status_rejects_apply_without_writes(product):
    repo, _, _ = product
    with pytest.raises(SystemExit):
        a.f7.main(["--repo", str(repo), "--status", "--apply"])
    assert not (repo / ".git/agf-adoption.json").exists()


@pytest.fixture
def no_toml_parser(monkeypatch):
    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", None)
    parser = platforms._load_toml_parser()
    assert parser is None
    monkeypatch.setattr(platforms, "_tomllib", parser)


def test_tomli_backport_is_used_when_stdlib_parser_is_missing(monkeypatch):
    backport = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", backport)
    assert platforms._load_toml_parser() is backport


@pytest.mark.parametrize("present", [False, True])
def test_status_without_toml_parser_keeps_other_platforms_visible(product, no_toml_parser, capsys, present):
    repo, _, calls = product
    if present:
        config = repo / ".codex/config.toml"
        config.parent.mkdir()
        config.write_text("[features]\nhooks = true\n", encoding="utf-8")
    assert a.f7.main(["--repo", str(repo), "--status", "--format", "json"]) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["status"] == "local_only"
    row = body["report"]["platforms"]["codex"]
    assert row["configuration_status"] == ("blocked" if present else "not_requested")
    if present:
        assert "Install tomli or use Python 3.11+" in row["configuration_reason"]
        assert not row["observed_configured"] and "hook_trust" not in row
    assert body["catalog"]["claude"]["tool_hooks"]["supported"]
    assert calls == [] and not (repo / ".git/agf-adoption.json").exists()


@pytest.mark.parametrize("flags", [[], ["--apply"]], ids=["preview", "apply"])
def test_adopt_codex_without_toml_parser_fails_closed(product, no_toml_parser, capsys, flags):
    repo, _, calls = product
    config = repo / ".codex/config.toml"
    config.parent.mkdir()
    config.write_text("[features]\nhooks = true\n", encoding="utf-8")
    before = config.read_bytes()
    assert a.f7.main(["--repo", str(repo), "--adopt-all", "--authorize", "codex:tool_hooks",
                      "--format", "json", *flags]) == 1
    body = json.loads(capsys.readouterr().out)
    codex = body["preview"]["platforms"]["codex"]
    assert codex["status"] == "blocked" and "tomli" in codex["reason"]
    assert codex["write_goals"] == [] and body["write_targets"] == {}
    assert config.read_bytes() == before and not (config.parent / "hooks.json").exists()
    assert calls == [] and not (repo / ".git/agf-adoption.json").exists()


def test_initialization_requires_exact_approved_url(product):
    repo, args, calls = product
    path = "additional/ai-governance-framework"
    (repo / ".gitmodules").write_text(
        f'[submodule "{path}"]\n path = {path}\n url = https://unapproved.invalid/ai-governance-framework.git\n'
    )
    args.init_missing = True
    with pytest.raises(ValueError):
        a._locate(args)
    assert not (repo / path).exists() and calls == []


def test_dirty_managed_input_blocks_apply(product, capsys):
    repo, args, calls = product
    source = repo / "AGENTS.md"
    source.write_text("local edit")
    assert a.run(args) == 1
    assert "AGENTS.md" in json.loads(capsys.readouterr().out)["error"]
    assert source.read_text() == "local edit" and "apply" not in calls


def test_offline_fallback_cannot_claim_latest(product, monkeypatch):
    repo, args, _ = product
    monkeypatch.setattr(a, "_source", lambda *args: ("upstream", "upstream"))
    monkeypatch.setattr(a.backend, "_resolve_target_head", lambda *args, **kw: ("pin", "local_tracking_ref_fallback"))
    with pytest.raises(ValueError, match="Offline"):
        a._select(repo, ROOT, "agf", args)


def test_target_drift_blocks_apply_before_writing(product, monkeypatch, capsys):
    repo, args, calls = product
    monkeypatch.setattr(a, "_locate", lambda args: (repo, "agf", ROOT))
    monkeypatch.setattr(a, "_select", lambda *args: (a._git(ROOT, "rev-parse", "HEAD"), "fresh", None))
    assert a.run(args) == 1
    assert "Target changed" in json.loads(capsys.readouterr().out)["error"]
    assert calls == ["dry_run"] and not (repo / "AGENTS.md").exists()


def test_correct_hooks_do_not_upgrade_incomplete_framework_status(product, monkeypatch, capsys):
    repo, args, calls = product
    original = a.f7.run_f7_full_update

    def partial(**kwargs):
        result = original(**kwargs)
        if kwargs.get("apply"):
            result.f7_final_status = "partially_updated"
        return result
    monkeypatch.setattr(a.f7, "run_f7_full_update", partial)
    assert a.run(args) == 1
    body = json.loads(capsys.readouterr().out)
    assert body["status"] == "partial" and body["configuration"]["complete"] is True
    assert a.run(args) == 1
    repeat = json.loads(capsys.readouterr().out)
    assert repeat["base_reused"] and repeat["changed"] == []
    assert repeat["framework_status"] == "partially_updated" and repeat["status"] == "partial"
    assert calls.count("apply") == 1


def test_legacy_partial_exit_hands_off_to_current_adoption(product, monkeypatch, capsys):
    repo, _, calls = product
    rev = a._git(ROOT, "rev-parse", "HEAD")
    path = "ai-governance-framework"
    original = a.f7.run_f7_full_update

    def legacy_partial(**kwargs):
        return a.f7.F7Result(True, "apply", str(repo), "submodule_consumer", "partially_updated",
                             stages={"framework_pointer": "updated"})

    monkeypatch.setattr(a.f7, "run_f7_full_update", legacy_partial)
    cli = ["--repo", str(repo), "--framework-root", str(ROOT), "--format", "json"]
    assert a.f7.main([*cli, "--apply"]) == 0
    legacy = capsys.readouterr()
    assert json.loads(legacy.out)["f7_final_status"] == "partially_updated"
    assert "Legacy F-7 apply reported a partial update" in legacy.err
    assert not (repo / ".git/agf-adoption.json").exists()

    # Model the reviewed legacy pin. Actual runtime reconciliation and
    # checkpoint persistence are exercised against this on-disk product.
    monkeypatch.setattr(a, "_locate", lambda args: (repo, path, ROOT))
    monkeypatch.setattr(a, "_select", lambda *args: (rev, "fixture", None))
    monkeypatch.setattr(a, "_source", lambda *args: None)
    monkeypatch.setattr(a, "_pinned_revision", lambda root, module, target: (root, module, target) == (repo, path, rev))
    monkeypatch.setattr(a.backend, "_require_clean_nested", lambda checkout: None)

    def aligned_backend(**kwargs):
        result = original(**kwargs)
        result.details["submodule_backend"] = {"target_head": rev}
        result.stages["framework_pointer"] = "already_current"
        return result

    monkeypatch.setattr(a.f7, "run_f7_full_update", aligned_backend)
    assert a.f7.main([*cli, "--status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["status"] == "local_only" and status["local_pin_matches"]
    assert not status["configuration"]["complete"]

    adopt = [*cli, "--adopt-all", "--authorize", "claude:tool_hooks"]
    assert a.f7.main(adopt) == 0
    assert json.loads(capsys.readouterr().out)["f7"]["stages"]["framework_pointer"] == "already_current"
    code = a.f7.main([*adopt, "--apply"])
    applied = json.loads(capsys.readouterr().out)
    assert code == 0, (applied.get("error"), applied.get("report_error"), applied.get("common_gaps"))
    assert applied["status"] == "configured" and path not in applied["changed"]
    assert a.f7.main([*adopt, "--apply"]) == 0
    repeated = json.loads(capsys.readouterr().out)
    assert repeated["base_reused"] and repeated["changed"] == []
    assert calls.count("apply") == 1


def test_no_catalog_no_write(product, capsys):
    repo, args, calls = product
    args.authorize = ["claude:future_capability"]
    assert a.run(args) == 1
    assert "Unknown" in json.loads(capsys.readouterr().out)["error"]
    assert calls == []


def test_legacy_override_cannot_enable_explicitly_disabled_lifecycle(product, capsys):
    repo, args, calls = product
    args.codex_lifecycle = True
    args.disable = ["codex:tool_hooks"]
    assert a.run(args) == 1
    assert "legacy" in json.loads(capsys.readouterr().out)["error"]
    assert not (repo / ".codex").exists() and calls == []


def test_branch_change_retains_goal_as_history_only(product, capsys, monkeypatch):
    repo, args, calls = product
    args.disable = ["codex:tool_hooks"]
    assert a.run(args) == 0
    capsys.readouterr()
    identity = a._identity(repo, ROOT, None)
    monkeypatch.setattr(a, "_identity", lambda *_: {**identity, "branch": "other"})
    args.status, args.apply, args.authorize, args.disable = True, False, [], []
    assert a.run(args) == 0
    body = json.loads(capsys.readouterr().out)
    assert body["previous_goal"]["stale"] == ["branch"]
    assert body["write_targets"] == {}
    assert body["report"]["inventory"]["goal_source"] == "historical_checkpoint"
    assert body["report"]["inventory"]["write_authorized"] == 0
    args.format = "human"
    monkeypatch.setattr(a.f7, "_format_governance_maturity_stage", lambda *_: [])
    assert a.run(args) == 0
    rendered = capsys.readouterr().out
    assert "前次核准目標重查" in rendered and "本次核准的平台能力" not in rendered
    assert body["disabled"] == {"codex": ["tool_hooks"]}
    assert body["report"]["inventory"]["goal_count"] == 2
    assert body["report"]["inventory"]["authorized"] == 0
    assert body["report"]["platforms"]["claude"]["effective"] == "UNKNOWN"
    assert calls.count("apply") == 1


def test_verified_platforms_cannot_hide_missing_target_resource(product, capsys, monkeypatch):
    _, args, _ = product
    original = report.build_report

    def missing(*pos, **kwargs):
        result = original(*pos, **kwargs)
        result["common_resources"]["dispatch_support"]["installed_availability"] = "MISSING_FROM_INSTALLED"
        return result

    monkeypatch.setattr(report, "build_report", missing)
    assert a.run(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["configuration"]["complete"] is True
    assert result["common_gaps"] == ["dispatch_support"]
    assert result["status"] == "incomplete"


def test_controller_selects_entire_approved_catalog_without_explicit_targets(product, capsys):
    repo, _, calls = product
    checks = set()

    def controller(identity, revision, platform, cap):
        assert identity["root"] == str(repo) and identity["revision"] == revision
        checks.add((platform, cap))
        return platform == "claude" and cap in {"tool_hooks", "failure_hooks"}

    assert a.f7.main(["--repo", str(repo), "--adopt-all", "--apply", "--format", "json"],
                     runtime_authority=controller) == 0
    result = json.loads(capsys.readouterr().out)
    assert checks == {(name, cap) for name, entries in result["catalog"].items()
                      for cap, spec in entries.items() if spec["classification"] == "supported"}
    assert result["write_targets"] == {"claude": ["failure_hooks", "tool_hooks"]}
    assert result["goal_source"] == "controller" and calls == ["dry_run", "apply"]
    assert not (repo / ".codex/hooks.json").exists()
    assert "PostToolUseFailure" in (repo / ".claude/settings.json").read_text()


def test_opt_out_and_revocation_are_enforced_before_approval_or_write(product, capsys):
    repo, args, calls = product
    args.authorize = []
    args.disable = ["claude:failure_hooks"]

    def revoked(identity, revision, platform, cap):
        assert (platform, cap) != ("claude", "failure_hooks")
        return not calls and platform == "claude" and cap == "tool_hooks"

    args.runtime_authority = revoked
    assert a.run(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert "authorization changed" in result["error"]
    assert result["write_targets"] == {} and calls == ["dry_run"]
    assert not (repo / ".claude").exists()


@pytest.mark.parametrize("drift", ["none", "no_digest", "modified", "other_product", "local_edit", "history"])
def test_controller_approved_preview_cannot_be_retargeted(product, capsys, tmp_path, drift):
    repo, args, calls = product
    args.apply = False
    assert a.run(args) == 0
    doc = json.loads(capsys.readouterr().out)
    if drift == "other_product":
        doc["identity"]["root"] = "different product"
    if drift == "history":
        doc["goal_source"] = "historical_checkpoint"
    file = tmp_path / "operator preview.json"
    file.write_text(json.dumps(doc), encoding="utf-8")
    digest = a.sha256(file.read_bytes()).hexdigest()
    if drift == "modified":
        file.write_bytes(file.read_bytes() + b" ")
    elif drift == "local_edit":
        (repo / "AGENTS.md").write_text("someone else's change")
    flags = ["--repo", str(repo), "--adopt-all", "--apply", "--approved-preview", str(file), "--format", "json"]
    if drift != "no_digest":
        flags += ["--approved-preview-sha256", digest]
    rc = a.f7.main(flags)
    body = json.loads(capsys.readouterr().out)
    if drift == "none":
        assert rc == 0 and body["goal_source"] == "approved_preview"
        assert body["write_targets"] == {"claude": ["failure_hooks", "tool_hooks"]}
        assert "PostToolUseFailure" in (repo / ".claude/settings.json").read_text()
    else:
        assert rc == 1 and body["status"] == "blocked" and "apply" not in calls
        assert not (repo / ".claude").exists()
        if drift == "local_edit":
            assert (repo / "AGENTS.md").read_text() == "someone else's change"


def test_without_grant_reports_actual_configuration_and_cannot_write(product, capsys):
    repo, args, _ = product
    assert a.run(args) == 0
    capsys.readouterr()
    args.status, args.apply = True, False
    args.authorize = ["codex:tool_hooks"]
    assert a.run(args) == 0
    body = json.loads(capsys.readouterr().out)
    claude = body["report"]["platforms"]["claude"]["capabilities"]
    assert claude["tool_hooks"]["configured"] is True and not claude["tool_hooks"]["authorized"]
    assert claude["memory_delivery"]["configured"] is False
    assert body["write_targets"] == {}
    assert not any(row["write_goals"] for row in body["preview"]["platforms"].values())


def test_approved_preview_rejects_late_platform_edit(product, monkeypatch, capsys, tmp_path):
    repo, args, calls = product
    args.apply = False
    assert a.run(args) == 0
    plan = tmp_path / "preview.json"
    plan.write_bytes(capsys.readouterr().out.encode("utf-8"))
    digest = a.sha256(plan.read_bytes()).hexdigest()
    actual = a.reconcile
    config = repo / ".claude/settings.json"
    foreign = b'{"customSetting":"late concurrent change"}'

    def concurrent_edit(*pos, **kw):
        if kw.get("apply"):
            config.parent.mkdir(exist_ok=True)
            config.write_bytes(foreign)
        return actual(*pos, **kw)

    monkeypatch.setattr(a, "reconcile", concurrent_edit)
    rc = a.f7.main(["--repo", str(repo), "--adopt-all", "--apply", "--approved-preview", str(plan),
                    "--approved-preview-sha256", digest, "--format", "json"])
    result = json.loads(capsys.readouterr().out)
    assert rc == 1 and result["status"] == "blocked"
    assert "changed after preview" in result["error"]
    assert config.read_bytes() == foreign

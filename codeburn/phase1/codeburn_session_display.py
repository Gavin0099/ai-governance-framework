#!/usr/bin/env python3
"""
CodeBurn Stop Hook ??Session Token Display (P6)

Triggered by Claude Code Stop hook after each session.
Displays per-session token reconstruction + rolling 5h/7d windows.

Epistemic contract (V-1, P6 Scope Constraints):
  - All displayed values are Class C: observer-reconstructed, not provider-measured
  - analysis_safe_for_decision = 0 ??display is for observability only
  - Codex rate_limits.used_percent: read from JSONL, not stored in DB
  - Claude 5h/7d: rolling window from DB (token counts, not % ??limit unknown)
  - Fail-silent by design (hook always exits 0)

Usage:
  Called via Stop hook: python codeburn/phase1/codeburn_session_display.py
  Or manually: python codeburn/phase1/codeburn_session_display.py --transcript PATH

DB path (persistent, for rolling windows):
  Env CODEBURN_DB  ??override path
  Default: ~/.codeburn/codeburn.db
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from codex_usage_fields import legacy_missing_io_fields
else:
    from .codex_usage_fields import legacy_missing_io_fields


def _load_g4():
    """The copied CodeBurn distribution can start without the framework."""
    try:
        if __package__ in (None, ""):
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from scripts import g4_work_item_observer
        return g4_work_item_observer
    except ImportError:
        print("CodeBurn: 用量 UNKNOWN；需要完整 framework checkout 才能載入 G4 解析器。", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Persistent DB helpers
# ---------------------------------------------------------------------------

def _get_db_path() -> Path:
    env = os.environ.get("CODEBURN_DB")
    if env:
        return Path(env)
    return Path.home() / ".codeburn" / "codeburn.db"


def _ensure_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema)
    conn.commit()
    return conn


def _rolling_window(conn: sqlite3.Connection, provider: str, hours: int) -> tuple[int, int]:
    """Return (prompt_tokens, completion_tokens) for provider in last N hours."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(prompt_tokens), 0)     AS pt,
            COALESCE(SUM(completion_tokens), 0) AS ct
        FROM steps
        WHERE provider = ? AND started_at >= ?
        """,
        (provider, cutoff),
    ).fetchone()
    return (row["pt"] if row else 0), (row["ct"] if row else 0)


# ---------------------------------------------------------------------------
# JSONL parsers
# ---------------------------------------------------------------------------

def _transcript_metadata(path: Path) -> dict:
    """Read identities/display metadata and field gaps; token arithmetic belongs to G4."""
    metadata = dict(session_ids=set(), message_ids=set(), first_ts=None, last_ts=None,
                    rate_used_pct=None, rate_resets_at=None, provider=None,
                    legacy_missing_io_fields=set())
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(rec, dict):
                    continue
                metadata["legacy_missing_io_fields"].update(legacy_missing_io_fields(rec))
                sid = next((value.strip() for key in ("sessionId", "session_id")
                            if isinstance(value := rec.get(key), str) and value.strip()), None)
                if sid:
                    metadata["session_ids"].add(sid)
                ts = rec.get("timestamp")
                if ts:
                    if metadata["first_ts"] is None:
                        metadata["first_ts"] = ts
                    metadata["last_ts"] = ts
                message = rec.get("message")
                if rec.get("type") == "assistant" and isinstance(message, dict):
                    mid = message.get("id")
                    if isinstance(mid, str) and mid.strip() and isinstance(message.get("usage"), dict):
                        metadata["message_ids"].add((sid, mid.strip()))
                payload = rec.get("payload")
                if rec.get("type") in {"session_meta", "token_usage_record"}:
                    metadata["provider"] = metadata["provider"] or "codex"
                if rec.get("type") == "event_msg" and isinstance(payload, dict) and payload.get("type") == "token_count":
                    metadata["provider"] = metadata["provider"] or "codex"
                if rec.get("type") == "assistant" and isinstance(message, dict):
                    metadata["provider"] = metadata["provider"] or "claude"
                if rec.get("type") == "event_msg" and isinstance(payload, dict):
                    rl = payload.get("rate_limits")
                    if isinstance(rl, dict) and rl.get("used_percent") is not None:
                        metadata["rate_used_pct"] = rl["used_percent"]
                        metadata["rate_resets_at"] = rl.get("resets_at")
    except OSError:
        pass
    return metadata


def _parse_claude_jsonl(path: Path, _metadata=None) -> dict:
    """Adapt the existing G4 Claude message/session deduplication for display."""
    metadata = _metadata if _metadata is not None else _transcript_metadata(path)
    fields = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    usage = dict.fromkeys(fields)
    incomplete = True
    g4 = _load_g4()
    if g4 is not None:
        try:
            parsed = g4.parse_claude_transcripts(
                [path], expected_session_ids=metadata["session_ids"] or {path.stem},
            )
            usage = parsed["usage"]
            incomplete = parsed["cost_completeness"] != "complete"
        except (OSError, ValueError, RecursionError):
            pass
    inp, out, cc, cr = (usage[key] for key in fields)
    return {
        "provider": "claude",
        "usage_incomplete": incomplete,
        "turns": len(metadata["message_ids"]),
        "prompt_tokens": inp,
        "completion_tokens": out,
        "cache_create_tokens": cc,
        "cache_read_tokens": cr,
        "rate_limit_tokens": inp + cc + cr if all(v is not None for v in (inp, cc, cr)) else None,
        **{key: metadata[key] for key in ("first_ts", "last_ts", "rate_used_pct", "rate_resets_at")},
    }


def _parse_codex_jsonl(path: Path, _metadata=None) -> dict:
    """Adapt G4 thread-bound cumulative usage; never sum last_token_usage."""
    metadata = _metadata if _metadata is not None else _transcript_metadata(path)
    inp = out = None
    turns = 0
    incomplete = True
    g4 = _load_g4()
    if g4 is not None:
        try:
            parsed = g4.parse_codex_rollout_dirs([path])
            turns = sum(session["token_events"] for session in parsed["sessions"])
            incomplete = not parsed["parsed_files_valid"]
            if any(session["has_token_usage"] for session in parsed["sessions"]):
                inp = parsed["known_totals"]["input_tokens"]
                out = parsed["known_totals"]["output_tokens"]
        except (OSError, ValueError, RecursionError):
            pass
    # A later complete event does not prove the legacy gap is covered (e.g. a
    # reset or another thread). Retain each affected field as unknown, in either order.
    missing = metadata["legacy_missing_io_fields"]
    if "input_tokens" in missing:
        inp = None
    if "output_tokens" in missing:
        out = None
    incomplete = incomplete or bool(missing)
    return {
        "provider": "codex",
        "usage_incomplete": incomplete,
        "turns": turns,
        "prompt_tokens": inp,
        "completion_tokens": out,
        "visible_io_token_sum": inp + out if inp is not None and out is not None else None,
        "visible_io_missing_field_reason": (
            "legacy_cumulative_usage_missing_or_invalid:" + ",".join(sorted(missing)) if missing
            else "missing_or_invalid_cumulative_usage" if inp is None or out is None else None
        ),
        **{key: metadata[key] for key in ("first_ts", "last_ts", "rate_used_pct", "rate_resets_at")},
    }


def _detect_provider(path: Path) -> str:
    """Detect provider from JSONL content heuristics."""
    return _transcript_metadata(path)["provider"] or "claude"


# ---------------------------------------------------------------------------
# Ingest session into persistent DB for rolling window tracking
# ---------------------------------------------------------------------------

def _ingest_into_persistent_db(
    conn: sqlite3.Connection,
    session_id: str,
    summary: dict,
) -> None:
    """Write session token records into persistent DB for rolling window queries."""
    provider = summary["provider"]
    turns = summary["turns"]
    if turns == 0 or any(summary[key] is None for key in ("prompt_tokens", "completion_tokens")):
        return

    # Ensure session row exists
    existing = conn.execute(
        "SELECT session_id FROM sessions WHERE session_id = ?", (session_id,)
    ).fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO sessions (session_id, provider_summary) VALUES (?, ?)",
            (session_id, f"provider={provider}"),
        )

    # Check if already ingested (avoid double-counting)
    already = conn.execute(
        "SELECT COUNT(*) as n FROM steps WHERE session_id = ? AND provider = ?",
        (session_id, provider),
    ).fetchone()
    if already and already["n"] > 0:
        return  # already ingested this session

    # Write a single aggregate step for the session (not turn-by-turn)
    # This is sufficient for rolling window queries
    ts = summary.get("last_ts") or datetime.now(timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO steps
            (session_id, provider, step_kind, started_at,
             prompt_tokens, completion_tokens, total_tokens,
             token_source, real_time_observed)
        VALUES (?, ?, 'execution', ?, ?, ?, NULL, 'unknown', 0)
        """,
        (
            session_id,
            provider,
            ts,
            summary["prompt_tokens"],
            summary["completion_tokens"],
        ),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

def _fmt(n: Optional[int]) -> str:
    """Format token count with commas, retaining unknown fields."""
    if n is None:
        return "UNKNOWN"
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n:,}"
    return str(n)


def _bar(pct: float, width: int = 20) -> str:
    """ASCII progress bar for percentage."""
    filled = int(round(pct / 100 * width))
    filled = max(0, min(width, filled))
    bar = "#" * filled + "-" * (width - filled)
    return f"[{bar}] {pct:.0f}%"


def _resets_in(resets_at: Optional[str]) -> str:
    if not resets_at:
        return ""
    try:
        reset_dt = datetime.fromisoformat(resets_at.replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        delta = reset_dt - now
        if delta.total_seconds() <= 0:
            return " (resetting...)"
        h, rem = divmod(int(delta.total_seconds()), 3600)
        m = rem // 60
        return f" (resets in {h}h {m:02d}m)"
    except Exception:
        return ""


def _read_session_pct() -> Optional[dict]:
    """
    Read Claude session % from notification hook sidecar file.
    Written by codeburn_notification_hook.py when Claude Code fires a rate-limit notification.
    Returns dict with {session_pct, resets_in, recorded_at} or None if not available.
    """
    sidecar = Path.home() / ".codeburn" / "session_rate_pct.json"
    try:
        if not sidecar.exists():
            return None
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        # Only use if recorded in the last 6 hours (stale beyond that)
        recorded = datetime.fromisoformat(data.get("recorded_at", ""))
        if (datetime.now(timezone.utc) - recorded).total_seconds() > 6 * 3600:
            return None
        return data
    except Exception:
        return None


def _get_warn_threshold(provider: str) -> Optional[int]:
    """
    Read advisory warning threshold from environment.

    Env vars:
      CODEBURN_CLAUDE_5H_ADVISORY_WARN_THRESHOLD
      CODEBURN_CODEX_5H_ADVISORY_WARN_THRESHOLD

    Epistemic status of this value:
      - Derived from ONE observed calibration point (cache-inclusive tokens at X% session)
      - cache_read_input_tokens accounting regime NOT verified against Anthropic quota semantics
      - billing / rate-limiting / subscription accounting may differ for the same token category
      - "same field name" (cache_read_input_tokens) ≠ "same accounting unit" across regimes
      - This is an observed saturation heuristic, NOT a verified provider quota boundary

    Permitted use: advisory warning / usage anomaly observation
    Forbidden use: "X% of Anthropic limit" claims, decision authority
    """
    key = {
        "claude": "CODEBURN_CLAUDE_5H_ADVISORY_WARN_THRESHOLD",
        "codex":  "CODEBURN_CODEX_5H_ADVISORY_WARN_THRESHOLD",
    }.get(provider)
    if key is None:
        return None
    val = os.environ.get(key, "").strip()
    if not val:
        return None
    try:
        n = int(val)
        return n if n > 0 else None
    except ValueError:
        return None


def _warn_threshold_pct(tokens: int, threshold: int) -> float:
    """Return how far past the warning threshold we are (0.0 = at threshold)."""
    return max(0.0, (tokens - threshold) / threshold * 100)


def _show_visible_io_sum_enabled() -> bool:
    return os.environ.get("CODEBURN_SHOW_VISIBLE_IO_SUM", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def display(
    session_id: str,
    summary: dict,
    conn: Optional[sqlite3.Connection],
) -> None:
    provider = summary["provider"]
    turns = summary["turns"]
    pt = summary["prompt_tokens"]
    ct = summary["completion_tokens"]
    cache_create = summary.get("cache_create_tokens", 0)
    cache_read = summary.get("cache_read_tokens", 0)
    rate_limit_tokens = summary.get("rate_limit_tokens")
    provider_reported_percent = summary["rate_used_pct"]
    rate_resets = summary["rate_resets_at"]

    W = 64
    sep = "-" * W

    print()
    print(f"+{sep}+")
    print(f"|  CodeBurn | Session Token Summary | Class C{' ' * (W - 45)}|")
    print(f"|  observer-reconstructed | not decision-authoritative{' ' * (W - 53)}|")
    print(f"+{sep}+")
    print(f"|  provider : {provider:<51}|")
    print(f"|  session  : {session_id[:8]}...{' ' * (W - 22)}|")
    print(f"|  turns    : {turns:<51}|")
    print(f"|  input    : {_fmt(pt):>10}  tokens (reconstructed){' ' * (W - 46)}|")
    print(f"|  output   : {_fmt(ct):>10}  tokens (reconstructed){' ' * (W - 46)}|")
    if summary.get("usage_incomplete"):
        line = "  用量不完整；顯示已知值，未知欄位為 UNKNOWN"
        print(f"|{line:<{W}}|")
    if provider == "codex" and _show_visible_io_sum_enabled():
        visible_sum = summary.get("visible_io_token_sum")
        missing_reason = summary.get("visible_io_missing_field_reason")
        value_text = _fmt(visible_sum) if visible_sum is not None else "UNKNOWN"
        print(f"+{sep}+")
        line = "  範圍: 單一 transcript/session，不是全部 run 總和"
        print(f"|{line:<{W}}|")
        line = f"  回合數: {turns}"
        print(f"|{line:<{W}}|")
        line = f"  輸入: {_fmt(pt)} tokens (重建值)"
        print(f"|{line:<{W}}|")
        line = f"  輸出: {_fmt(ct)} tokens (重建值)"
        print(f"|{line:<{W}}|")
        line = f"  可見 I/O token 加總: {value_text} | Class C 觀測值"
        print(f"|{line:<{W}}|")
        line = "  不是帳單真值 | 不是效率指標 | 不可跨 provider 比較"
        print(f"|{line:<{W}}|")
        if missing_reason is not None:
            line = f"  missing_field_policy=null_not_zero reason={missing_reason}"
            print(f"|{line:<{W}}|")
    if provider == "claude":
        print(f"|  cache+   : {_fmt(cache_create):>10}  creation cache tokens{' ' * (W - 47)}|")
        print(f"|  cache=   : {_fmt(cache_read):>10}  read cache tokens{' ' * (W - 47)}|")
        if rate_limit_tokens is not None:
            line = f"  observed_rate_limit_tokens: {_fmt(rate_limit_tokens)} (reconstructed)"
            print(f"|{line:<{W}}|")

    # Codex: 5h rate limit from JSONL
    if provider == "codex" and provider_reported_percent is not None:
        reset_str = _resets_in(rate_resets)
        bar = _bar(provider_reported_percent)
        print(f"+{sep}+")
        line = f"  provider_reported_percent  {bar}{reset_str}"
        print(f"|{line:<{W}}|")

    # Claude: 5h % from notification hook sidecar (provider-reported, not reconstructed)
    if provider == "claude":
        pct_data = _read_session_pct()
        if pct_data:
            pct = pct_data.get("session_pct", 0)
            resets = pct_data.get("resets_in", "")
            reset_str = f"  resets in {resets}" if resets else ""
            bar = _bar(pct)
            print(f"+{sep}+")
            line = f"  provider_reported_percent  {bar}{reset_str}"
            print(f"|{line:<{W}}|")
            src = f"  (provider-reported via notification hook)"
            print(f"|{src:<{W}}|")

    # Rolling windows from DB
    pt5 = ct5 = pt7d = ct7d = 0
    if conn is not None:
        print(f"+{sep}+")
        print(f"|  Rolling windows (Class C | all sessions){' ' * (W - 42)}|")
        pt5, ct5 = _rolling_window(conn, provider, 5)
        pt7d, ct7d = _rolling_window(conn, provider, 24 * 7)
        line5h = f"  last 5h : in={_fmt(pt5)}  out={_fmt(ct5)}"
        line7d = f"  last 7d : in={_fmt(pt7d)}  out={_fmt(ct7d)}"
        print(f"|{line5h:<{W}}|")
        print(f"|{line7d:<{W}}|")
        if pt is None or ct is None:
            line = "  本 session 用量未知／不完整，未計入；rolling window 為下限"
            print(f"|{line:<{W}}|")
        elif summary.get("usage_incomplete"):
            line = "  本 session 用量不完整；rolling window 為下限"
            print(f"|{line:<{W}}|")

    print(f"+{sep}+")

    # Advisory warning: cache-inclusive 5h tokens vs. observed saturation heuristic
    # NOT a verified provider quota boundary. See _get_warn_threshold() docstring.
    advisory_threshold = _get_warn_threshold(provider)
    if conn is not None and advisory_threshold is not None and pt5 >= advisory_threshold:
        over_pct = _warn_threshold_pct(pt5, advisory_threshold)
        print(f"|{'!' * W}|")
        warn1 = f"  !! ADVISORY: cache-inclusive 5h tokens {_fmt(pt5)} >= {_fmt(advisory_threshold)}"
        warn2 = f"  !! Observed saturation heuristic -- NOT verified Anthropic quota boundary"
        warn3 = f"  !! cache_read accounting regime not confirmed. Check claude.ai for actual %."
        print(f"|{warn1:<{W}}|")
        print(f"|{warn2:<{W}}|")
        print(f"|{warn3:<{W}}|")
        print(f"|{'!' * W}|")
    elif conn is not None and advisory_threshold is None and provider == "claude":
        hint = "  Tip: CODEBURN_CLAUDE_5H_ADVISORY_WARN_THRESHOLD=<n> (observed heuristic)"
        print(f"|{hint:<{W}}|")

    print()


def _display_no_data(reason: str, session_id: Optional[str] = None) -> None:
    """Always show a compact status panel when tokens are unavailable."""
    W = 64
    sep = "-" * W
    sid = (session_id or "unknown")[:8]
    print()
    print(f"+{sep}+")
    print(f"|  CodeBurn | Session Token Summary | Class C{' ' * (W - 45)}|")
    print(f"|  status   : no token display{' ' * (W - 30)}|")
    print(f"+{sep}+")
    print(f"|  session  : {sid}...{' ' * (W - 22)}|")
    print(f"|  reason   : {reason:<51}|")
    print(f"+{sep}+")
    print()


def _extract_transcript_and_session(hook_data: dict) -> tuple[Optional[Path], Optional[str]]:
    """Best-effort extraction across stop-hook payload variants."""
    path_keys = (
        "transcript_path",
        "transcript",
        "log_path",
        "session_log_path",
        "conversation_path",
    )
    sid_keys = ("session_id", "sessionId", "id")

    def _find_path(d: dict) -> Optional[str]:
        for k in path_keys:
            v = d.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return None

    def _find_sid(d: dict) -> Optional[str]:
        for k in sid_keys:
            v = d.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return None

    tp = _find_path(hook_data)
    sid = _find_sid(hook_data)
    if tp:
        p = Path(tp)
        return p, sid or p.stem

    for nested_key in ("payload", "data", "context", "event"):
        nested = hook_data.get(nested_key)
        if not isinstance(nested, dict):
            continue
        tp = _find_path(nested)
        sid_nested = _find_sid(nested)
        if tp:
            p = Path(tp)
            return p, sid_nested or sid or p.stem
        if sid is None and sid_nested:
            sid = sid_nested

    return None, sid


def _debug_hook_payload(hook_data: dict) -> None:
    """Print a compact debug view of stop-hook stdin payload keys."""
    top_keys = sorted(hook_data.keys())
    print("[codeburn_session_display] hook payload debug")
    print(f"  top_level_keys: {top_keys}")
    for nested_key in ("payload", "data", "context", "event"):
        nested = hook_data.get(nested_key)
        if isinstance(nested, dict):
            print(f"  {nested_key}_keys: {sorted(nested.keys())}")
    tp, sid = _extract_transcript_and_session(hook_data)
    print(f"  detected_transcript: {str(tp) if tp else None}")
    print(f"  detected_session_id: {sid}")


def _discover_latest_transcript(session_id_hint: Optional[str] = None) -> tuple[Optional[Path], Optional[str]]:
    """Fallback discovery when hook payload does not provide transcript_path."""
    roots = [
        Path.home() / ".codex" / "sessions",
        Path.home() / ".claude" / "projects",
    ]

    # 1) If we have a session-id hint, try exact stem match first.
    if session_id_hint:
        for root in roots:
            if not root.exists():
                continue
            try:
                for p in root.rglob("*.jsonl"):
                    if p.stem == session_id_hint:
                        return p, session_id_hint
            except Exception:
                continue

    # 2) Otherwise pick the most recently modified plausible transcript.
    newest_path: Optional[Path] = None
    newest_mtime: float = -1.0
    for root in roots:
        if not root.exists():
            continue
        try:
            for p in root.rglob("*.jsonl"):
                name = p.name.lower()
                # Exclude known non-session JSONL artifacts
                if name == "session_index.jsonl":
                    continue
                if "observed-usage" in str(p).lower():
                    continue
                try:
                    mtime = p.stat().st_mtime
                except Exception:
                    continue
                if mtime > newest_mtime:
                    newest_mtime = mtime
                    newest_path = p
        except Exception:
            continue

    if newest_path is None:
        return None, session_id_hint
    return newest_path, (session_id_hint or newest_path.stem)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="CodeBurn session token display (Stop hook)",
        add_help=True,
    )
    parser.add_argument("--transcript", help="Path to session JSONL (overrides stdin)")
    parser.add_argument("--session-id", help="Session ID (overrides detection)")
    parser.add_argument("--no-db", action="store_true", help="Skip persistent DB (display only)")
    parser.add_argument(
        "--verbose-reason",
        action="store_true",
        help="Keep status panel even when transcript/tokens are unavailable",
    )
    parser.add_argument(
        "--debug-hook-json",
        action="store_true",
        help="Print hook stdin payload keys and detected transcript/session fields",
    )
    args = parser.parse_args()

    # 1. Get transcript path
    transcript_path: Optional[Path] = None
    session_id: Optional[str] = None

    if args.transcript:
        transcript_path = Path(args.transcript)
        session_id = args.session_id or transcript_path.stem
    else:
        # Read Stop hook stdin
        try:
            if not sys.stdin.isatty():
                hook_data = json.load(sys.stdin)
                if args.debug_hook_json and isinstance(hook_data, dict):
                    _debug_hook_payload(hook_data)
                transcript_path, extracted_sid = _extract_transcript_and_session(hook_data)
                session_id = args.session_id or extracted_sid
        except Exception:
            pass

    if transcript_path is None or not transcript_path.exists():
        discovered_path, discovered_sid = _discover_latest_transcript(session_id)
        if discovered_path is not None and discovered_path.exists():
            transcript_path = discovered_path
            session_id = session_id or discovered_sid
        else:
            _display_no_data("no_transcript_path_or_missing_file", session_id)
            return 0

    if session_id is None:
        session_id = transcript_path.stem

    # 2. Detect provider and parse
    metadata = _transcript_metadata(transcript_path)
    provider = metadata["provider"] or "claude"
    if provider == "codex":
        summary = _parse_codex_jsonl(transcript_path, metadata)
    else:
        summary = _parse_claude_jsonl(transcript_path, metadata)

    # 3. Persistent DB for rolling windows
    conn = None
    if not args.no_db:
        try:
            db_path = _get_db_path()
            conn = _ensure_db(db_path)
            _ingest_into_persistent_db(conn, session_id, summary)
        except Exception:
            conn = None  # fail-silent: display without DB

    # 4. Display
    try:
        display(session_id, summary, conn)
    except Exception:
        pass  # fail-silent

    if conn:
        try:
            conn.close()
        except Exception:
            pass

    return 0


if __name__ == "__main__":
    sys.exit(main())



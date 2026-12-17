"""Build a privacy-safe static Hugging Face Space bundle (data.json + icon) from jobs.db."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

JOB_AGENT_ROOT = Path(__file__).resolve().parent.parent
SPACE_STATIC_DIR = Path(__file__).resolve().parent

if str(JOB_AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(JOB_AGENT_ROOT))

from job_agent import salary  # noqa: E402
from job_agent.catalog import CATALOG  # noqa: E402
from job_agent.remote import mode_allowed, work_modes  # noqa: E402

FRESH_WINDOW_DAYS = 45


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    return data if isinstance(data, dict) else {}


def _clean_text(value: str | None, limit: int = 260) -> str:
    collapsed = re.sub(r"\s+", " ", value or "").strip()
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3].rstrip() + "..."


def _sensitive_tokens(profile: dict[str, Any]) -> list[str]:
    tokens: list[str] = []
    for key in ("email", "phone", "linkedin", "github"):
        val = str(profile.get(key) or "").strip()
        if len(val) >= 5:
            tokens.append(val.lower())
    name = str(profile.get("name") or "").strip()
    if len(name) >= 5:
        tokens.append(name.lower())
    return tokens


def _redact_if_needed(text: str, banned: list[str]) -> str:
    lowered = text.lower()
    for token in banned:
        if token and token in lowered:
            return ""
    # Strip any email-like string just in case
    return re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[redacted]", text)


def _source_health_summary(last_run: dict[str, Any]) -> dict[str, Any]:
    entries = last_run.get("source_results") or []
    ats_checked = 0
    ats_ok = 0
    ats_with_hits = 0
    feeds_summary: list[dict[str, Any]] = []
    blocked_boards: list[dict[str, Any]] = []

    for entry in entries:
        board = str(entry.get("board") or "")
        status = str(entry.get("status") or "")
        count = int(entry.get("count") or 0)
        if board.startswith(("greenhouse:", "ashby:", "lever:")):
            ats_checked += 1
            if status == "success":
                ats_ok += 1
                if count > 0:
                    ats_with_hits += 1
        elif board in ("remotive", "himalayas", "jobicy"):
            feeds_summary.append({"name": entry.get("source") or board, "status": status, "count": count})
        elif board in ("linkedin", "indeed") or status in ("failed", "paused"):
            blocked_boards.append(
                {
                    "name": entry.get("source") or board,
                    "status": status,
                    "note": str(entry.get("error") or ("Paused after prior blocks" if status == "paused" else status)),
                }
            )

    return {
        "last_run_status": last_run.get("status") or "unknown",
        "finished_at": last_run.get("finished_at") or datetime.now(UTC).isoformat(),
        "collected": int(last_run.get("collected") or 0),
        "new_jobs": int(last_run.get("new_jobs") or 0),
        "queued": int(last_run.get("queued") or 0),
        "catalog_size": len(CATALOG),
        "ats_checked": ats_checked,
        "ats_ok": ats_ok,
        "ats_with_hits": ats_with_hits,
        "feeds": feeds_summary,
        "blocked": blocked_boards,
    }


def main() -> None:
    cfg = _load_yaml(JOB_AGENT_ROOT / "config.yaml")
    profile = _load_yaml(JOB_AGENT_ROOT / "profile.yaml")
    banned = _sensitive_tokens(profile)

    last_run_path = JOB_AGENT_ROOT / "output" / "last-run.json"
    last_run = json.loads(last_run_path.read_text(encoding="utf-8")) if last_run_path.exists() else {}

    conn = sqlite3.connect(JOB_AGENT_ROOT / "jobs.db")
    conn.row_factory = sqlite3.Row
    try:
        modes = work_modes(cfg, profile, conn)
        home = str(profile.get("location") or "")
        rows = [dict(r) for r in conn.execute("SELECT * FROM jobs").fetchall()]
        # Read only applied/dismissed status flags to avoid publishing dismissed entries
        status_by_id = {
            r["job_id"]: r["status"]
            for r in conn.execute("SELECT job_id, status FROM app_jobs").fetchall()
        }
    finally:
        conn.close()

    now = time.time()
    cutoff = now - FRESH_WINDOW_DAYS * 86400
    public_jobs: list[dict[str, Any]] = []

    for r in rows:
        board = str(r.get("board") or "")
        if board == "sample" or int(r.get("added_by_user") or 0) == 1:
            continue
        if status_by_id.get(r["id"]) == "dismissed":
            continue
        if float(r.get("first_seen") or 0) < cutoff:
            continue
        if not mode_allowed(r, modes, home):
            continue
        score = r.get("score")
        if score is not None and int(score) == 0:
            # Exclude remote_filter / blacklist zero-scored non-matches
            continue

        title = _redact_if_needed(str(r.get("title") or "").strip(), banned)
        company = _redact_if_needed(str(r.get("company") or "").strip(), banned)
        url = str(r.get("direct_url") or r.get("url") or "").strip()
        if not title or not url.startswith("http"):
            continue

        desc = str(r.get("description") or "")
        pay = salary.parse(desc)
        first_seen_ts = float(r.get("first_seen") or now)
        first_seen_iso = datetime.fromtimestamp(first_seen_ts, tz=UTC).strftime("%Y-%m-%d")

        reason_raw = str(r.get("score_reason") or "").strip()
        reason_clean = _redact_if_needed(_clean_text(reason_raw, limit=180), banned) if score is not None else "Queued for local AI scoring"

        public_jobs.append(
            {
                "id": str(r["id"]),
                "board": board,
                "title": title,
                "company": company,
                "location": str(r.get("location") or "Remote (US)"),
                "url": url,
                "posted": str(r.get("posted") or ""),
                "first_seen": first_seen_iso,
                "first_seen_ts": int(first_seen_ts),
                "score": int(score) if score is not None else None,
                "score_reason": reason_clean,
                "pay_min": pay["min"] if pay else None,
                "pay_max": pay["max"] if pay else None,
                "pay_label": pay["label"] if pay else None,
                "snippet": _redact_if_needed(_clean_text(desc, limit=280), banned) or "Public posting on employer site.",
            }
        )

    public_jobs.sort(
        key=lambda j: (
            -(j["score"] if j["score"] is not None else -1),
            -j["first_seen_ts"],
            j["company"].lower(),
        )
    )

    board_counts: dict[str, int] = {}
    for j in public_jobs:
        board_counts[j["board"]] = board_counts.get(j["board"], 0) + 1

    payload = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "modes": modes,
        "fresh_window_days": FRESH_WINDOW_DAYS,
        "summary": {
            "total_public_remote": len(public_jobs),
            "scored_matches_55_plus": sum(1 for j in public_jobs if (j["score"] or 0) >= 55),
            "queued_unscored": sum(1 for j in public_jobs if j["score"] is None),
            "with_listed_pay": sum(1 for j in public_jobs if j["pay_min"] is not None),
            "board_counts": dict(sorted(board_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        },
        "source_health": _source_health_summary(last_run),
        "jobs": public_jobs,
    }

    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    lowered = serialized.lower()
    for token in banned:
        if token and token in lowered:
            raise RuntimeError("Privacy verification failed: sensitive profile token detected in data.json!")

    out_json = SPACE_STATIC_DIR / "data.json"
    out_json.write_text(serialized, encoding="utf-8")

    icon_src = JOB_AGENT_ROOT / "web" / "icon.png"
    if icon_src.exists():
        shutil.copy2(icon_src, SPACE_STATIC_DIR / "icon.png")
    # the demo page wears the app's own stylesheet, so it never drifts from the real screen
    style_src = JOB_AGENT_ROOT / "web" / "style.css"
    if style_src.exists():
        shutil.copy2(style_src, SPACE_STATIC_DIR / "style.css")

    print(
        f"Built Job Goblin static data: {len(public_jobs)} remote jobs "
        f"(scored>=55: {payload['summary']['scored_matches_55_plus']}, queued: {payload['summary']['queued_unscored']}) "
        f"-> {out_json} ({out_json.stat().st_size} bytes)"
    )


if __name__ == "__main__":
    main()

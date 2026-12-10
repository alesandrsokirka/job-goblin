"""Create a self-contained HTML report, including collection failures."""

import datetime
import html
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
import uuid

ROOT = Path(__file__).resolve().parent.parent

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Job digest — {date}</title>
<style>
  :root {{ color-scheme: light dark; --bg: #f4f6fa; --card: #fff;
    --ink: #17243a; --muted: #556378; --line: #dce3ec; --accent: #155ac0; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: var(--bg); color: var(--ink);
    font: 16px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
  main {{ max-width: 960px; margin: 0 auto; padding: 44px 24px; }}
  header {{ margin-bottom: 24px; }}
  .eyebrow {{ font-size: 12px; font-weight: 700; letter-spacing: .12em;
    text-transform: uppercase; color: var(--accent); }}
  h1 {{ font-size: clamp(26px, 5vw, 38px); line-height: 1.2; margin: 8px 0; }}
  h2 {{ font-size: 19px; line-height: 1.4; margin: 0 0 6px; }}
  h3 {{ font-size: 16px; margin: 0 0 8px; }}
  a {{ color: var(--accent); text-underline-offset: 3px; }}
  .meta, .sub, footer {{ color: var(--muted); font-size: 14px; }}
  .stats {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px;
    margin: 22px 0; }}
  .stat, .job, .notice, .sources {{ background: var(--card);
    border: 1px solid var(--line); border-radius: 12px; }}
  .stat {{ padding: 16px 20px; }}
  .stat strong {{ display: block; font-size: 28px; line-height: 1.2; }}
  .stat span {{ font-size: 13px; color: var(--muted); }}
  .notice {{ padding: 18px 20px; border-left: 4px solid #16814b;
    margin: 20px 0; }}
  .notice.warning {{ border-left-color: #b87800; }}
  .notice.failed {{ border-left-color: #c53e3e; }}
  .notice p {{ margin: 0; }}
  .notice ul {{ margin: 10px 0 0; padding-left: 20px; }}
  .job {{ padding: 24px; margin: 16px 0; overflow-wrap: anywhere; }}
  .job-heading {{ display: flex; align-items: flex-start; gap: 18px;
    justify-content: space-between; }}
  .score {{ flex: 0 0 auto; padding: 6px 10px; border-radius: 9px;
    font-weight: 700; font-size: 18px; background: #e8edf4; color: #34445b; }}
  .score small {{ font-size: 11px; font-weight: 400; }}
  .score.hi {{ background: #e2f3e8; color: #136539; }}
  .score.mid {{ background: #fff0d6; color: #845000; }}
  .reason {{ margin: 14px 0 8px; font-size: 14px; }}
  details {{ border-top: 1px solid var(--line); padding-top: 12px;
    margin-top: 14px; }}
  summary {{ cursor: pointer; font-weight: 600; font-size: 14px; }}
  pre {{ white-space: pre-wrap; overflow-wrap: anywhere; font: inherit;
    font-size: 14px; padding: 16px; background: var(--bg); border-radius: 8px; }}
  .apply {{ display: inline-block; margin-top: 18px; font-weight: 600; }}
  .sources {{ margin: 24px 0; padding: 20px; overflow-x: auto; }}
  table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px; vertical-align: top;
    border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }}
  footer {{ margin-top: 28px; }}
  @media (max-width: 520px) {{ main {{ padding: 26px 16px; }}
    .job {{ padding: 18px; }} .stat {{ padding: 12px; }}
    .stat strong {{ font-size: 24px; }} }}
  @media (prefers-color-scheme: dark) {{ :root {{ --bg: #101824;
    --card: #192536; --ink: #edf2fa; --muted: #aebdd1;
    --line: #304057; --accent: #8cbbff; }} }}
</style></head><body><main>
<header><div class="eyebrow">Your local AI job agent</div>
<h1>Your daily job shortlist</h1>
<div class="meta">{date} · generated {time} · {boards}</div></header>
<section class="stats" aria-label="Run summary">
  <div class="stat"><strong>{collected}</strong><span>Postings collected</span></div>
  <div class="stat"><strong>{new_jobs}</strong><span>New jobs saved</span></div>
  <div class="stat"><strong>{count}</strong><span>Matches scoring ≥ {min_score}</span></div>
</section>
<p class="meta">Evaluated this run: {processed} · Waiting for evaluation: {queued} ·
Drafted notes: {letters} · Scoring at finish: {scoring}</p>
{notice}
{items}
{sources}
<footer>Generated locally by your AI job agent. Cover letters are drafts;
review their content for accuracy before use.</footer>
</main></body></html>"""


def _escape(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _safe_url(value) -> str | None:
    """Keep scraped URLs out of executable schemes and malformed links."""
    if not isinstance(value, str) or any(ord(c) < 32 for c in value):
        return None
    value = value.strip()
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() in {"http", "https"} and parsed.hostname:
            return value
    except ValueError:
        pass
    return None


def _job_card(job: dict) -> str:
    try:
        score = max(0, min(100, int(job.get("score") or 0)))
    except (TypeError, ValueError):
        score = 0
    score_class = "hi" if score >= 75 else "mid" if score >= 55 else "lo"
    url = _safe_url(job.get("url"))
    title = _escape(job.get("title") or "Untitled posting")
    link_attrs = f'href="{_escape(url)}" target="_blank" rel="noopener noreferrer"'
    heading = f"<a {link_attrs}>{title}</a>" if url else title
    meta = " · ".join(_escape(job.get(key)) for key in
                      ("company", "location", "board", "posted") if job.get(key))
    details = []
    if job.get("description"):
        details.append("<details><summary>Job description</summary><pre>"
                       + _escape(job["description"]) + "</pre></details>")
    else:
        details.append('<p class="meta">Full description unavailable; check the posting.</p>')
    if job.get("cover_letter"):
        details.append("<details><summary>Draft cover letter</summary><pre>"
                       + _escape(job["cover_letter"]) + "</pre></details>")
    method = job.get("scoring_method")
    method_label = (f'<div class="meta">Scoring: {_escape(method)}</div>' if method else "")
    action = (f'<a class="apply" {link_attrs}>Open posting →</a>' if url else
              '<p class="meta">Posting link unavailable.</p>')
    return (f'<article class="job"><div class="job-heading"><div><h2>{heading}</h2>'
            f'<div class="sub">{meta}</div></div><span class="score {score_class}">'
            f'{score}<small> / 100</small></span></div>'
            f'<p class="reason">{_escape(job.get("score_reason"))}</p>{method_label}'
            + "".join(details) + action + "</article>")


def _notice(info: dict, count: int) -> str:
    status = str(info.get("status", "success")).lower()
    errors = info.get("errors") or []
    if isinstance(errors, (str, dict)):
        errors = [errors]
    if status in {"failed", "error"}:
        css, title = "failed", "Search could not complete"
        body = "No reliable conclusion about available jobs can be drawn from this run."
    elif errors or status in {"partial", "degraded", "warning"}:
        css, title = "warning", "Search completed with issues"
        body = "Some collection or processing steps could not complete; results may be incomplete."
    elif status in {"dry_run", "sample", "test"}:
        css, title = "warning", "Sample run"
        body = "These are test postings, not live job opportunities."
    elif count:
        css, title = "", "Search complete"
        body = "New matches are listed below."
    else:
        css, title = "", "No new matches this run"
        body = "The search completed, but no new postings met your score threshold."
    issues = ("<ul>" + "".join(f"<li>{_escape(error)}</li>" for error in errors)
              + "</ul>") if errors else ""
    return (f'<section class="notice {css}" aria-label="Search status">'
            f"<h3>{title}</h3><p>{body}</p>{issues}</section>")


def _sources(info: dict) -> str:
    results = info.get("source_results") or []
    if isinstance(results, dict):
        results = [{"source": key, **(value if isinstance(value, dict) else
                    {"status": value})} for key, value in results.items()]
    rows = []
    for result in results:
        if not isinstance(result, dict):
            continue
        source = result.get("source", result.get("board", ""))
        search = result.get("search", result.get("keywords", ""))
        status = result.get("error") or result.get("status", "completed")
        count = result.get("count", result.get("collected", "—"))
        rows.append("<tr>" + "".join(f"<td>{_escape(value)}</td>" for value in
                                    (source, search, count, status)) + "</tr>")
    if not rows:
        return ""
    return ('<section class="sources"><h3>Source checks</h3><table><thead><tr>'
            '<th scope="col">Source</th><th scope="col">Search</th>'
            '<th scope="col">Postings</th><th scope="col">Result</th>'
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></section>")


def _atomic_write(path: Path, content: str) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, suffix=".tmp",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def build(jobs: list[dict], cfg: dict, run_info: dict | None = None) -> Path:
    """Write an archived report and atomically refresh ``latest.html``.

    A relative output directory is resolved against the project, independent
    of the scheduler's working directory. Pass a separate output directory
    for dry runs so sample reports never replace the live latest report.
    """
    now = datetime.datetime.now().astimezone()
    info = run_info or {}
    scoring = info.get("scoring", "See each match")
    if str(scoring).lower() in {"keyword", "keywords"}:
        scoring = "Keyword estimates"
    elif str(scoring).lower() == "ollama":
        scoring = "Local AI (Ollama)"
    boards = ", ".join(str(board) for board, enabled in cfg.get("boards", {}).items()
                       if enabled) or "No sources enabled"
    page = PAGE.format(
        date=_escape(now.strftime("%A, %B %d %Y")),
        time=_escape(now.strftime("%H:%M %Z")), boards=_escape(boards),
        collected=_escape(info.get("collected", len(jobs))),
        new_jobs=_escape(info.get("new_jobs", len(jobs))), count=len(jobs),
        processed=_escape(info.get("processed", len(jobs))),
        queued=_escape(info.get("queued", 0)),
        letters=_escape(info.get("letters", sum(bool(job.get("cover_letter")) for job in jobs))),
        scoring=_escape(scoring),
        min_score=_escape(cfg.get("min_score", 0)),
        notice=_notice(info, len(jobs)),
        items="\n".join(_job_card(job) for job in jobs), sources=_sources(info),
    )
    out_dir = Path(cfg.get("output", {}).get("dir", "output"))
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"digest-{now:%Y-%m-%d_%H%M%S_%f}-{uuid.uuid4().hex[:8]}.html"
    _atomic_write(path, page)
    _atomic_write(out_dir / "latest.html", page)
    return path

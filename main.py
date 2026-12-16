#!/usr/bin/env python3
"""Collect jobs, score locally and prepare candid AI-disclosed application notes."""
import argparse
import concurrent.futures
import copy
import datetime as dt
import json
import logging
import math
from logging.handlers import RotatingFileHandler
from pathlib import Path
import random
import sys
import time
import webbrowser

import yaml
from job_agent import db, digest, direct, news, onboarding, supervisor
from job_agent.brain import Brain
from job_agent.runtime import AlreadyRunning, run_lock
from job_agent.catalog import CATALOG
from job_agent.remote import exclusion_reason, expand_searches, mode_allowed, work_modes
from job_agent.scrapers import feeds, ashby, greenhouse, indeed, lever, linkedin

ROOT = Path(__file__).resolve().parent
log = logging.getLogger('agent')
SAMPLE_JOBS = [
    {'id': 'sample:analyst', 'board': 'sample', 'title': 'Data Analyst',
     'company': 'Example Analytics', 'location': 'Seattle, WA',
     'url': 'https://example.com/jobs/analyst', 'posted': 'Sample only',
     'description': 'Build Python and SQL ETL pipelines, Power BI dashboards, SSRS reports and data quality audits. 3+ years experience.'},
    {'id': 'sample:engineer', 'board': 'sample', 'title': 'Data Engineer',
     'company': 'Example Data', 'location': 'Remote (US)',
     'url': 'https://example.com/jobs/engineer', 'posted': 'Sample only',
     'description': 'Python automation, PostgreSQL, Microsoft SQL Server, Azure, and ETL pipelines. Collaborate with analysts.'},
    {'id': 'sample:unrelated', 'board': 'sample', 'title': 'Forklift Operator',
     'company': 'Example Warehouse', 'location': 'Seattle, WA',
     'url': 'https://example.com/jobs/operator', 'posted': 'Sample only',
     'description': 'Certified forklift operator needed for night shifts.'},
]


def configure_logging():
    (ROOT / 'logs').mkdir(exist_ok=True)
    handlers = [RotatingFileHandler(ROOT / 'logs' / 'agent.log', maxBytes=2_000_000,
                                   backupCount=5, encoding='utf-8')]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format='%(asctime)s %(name)-9s %(levelname)-7s %(message)s', force=True)


def load_yaml(name):
    path = ROOT / name
    if name == 'profile.yaml' and not path.exists():
        return {}   # first run: the app's setup wizard creates it
    value = yaml.safe_load(path.read_text(encoding='utf-8-sig')) or {}
    if not isinstance(value, dict):
        raise ValueError(f'{name} must contain a YAML mapping')
    return value


EMPLOYER_BOARDS = {'greenhouse': greenhouse, 'lever': lever, 'ashby': ashby}


def employer_sources(cfg, discovered=()):
    """Configured employer boards plus boards confirmed by direct-link discovery."""
    boards, seen, out = cfg.get('boards', {}), set(), []
    configured = [(ats, e) for ats, section in (('greenhouse', 'employers'), ('lever', 'companies'), ('ashby', 'companies'))
                  for e in (cfg.get(ats) or {}).get(section) or []]
    catalog = [(ats, {'token': token, 'name': name}) for ats, token, name in CATALOG] if cfg.get('catalog_boards', True) else []
    for ats, employer in configured + [(d['ats'], d) for d in discovered] + catalog:
        if not boards.get(ats, ats != 'greenhouse') or (ats, employer['token']) in seen:
            continue
        seen.add((ats, employer['token']))
        out.append((ats, employer['token'], employer.get('name') or employer['token']))
    return out


def collect_jobs(cfg, paused=None, discovered=()):
    """paused maps a source key ('linkedin', 'greenhouse:stripe') to its cooldown end."""
    jobs, results, errors, disabled = [], [], [], set()
    paused = paused or {}
    boards = cfg.get('boards', {})
    def read_board(source):
        ats, token, name = source
        try:
            return source, EMPLOYER_BOARDS[ats].search_board(token, name, cfg.get('searches', [])), None
        except Exception as exc:
            return source, [], exc
    todo = []
    for ats, token, name in employer_sources(cfg, discovered):
        key = f'{ats}:{token}'
        if key in paused:
            results.append({'source': f'{ats.title()}: {name}', 'board': key, 'status': 'paused', 'count': 0, 'until': paused[key]})
        else:
            todo.append((ats, token, name))
    # Public job-board APIs: a few at a time keeps a run short without hammering anyone.
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for (ats, token, name), found, exc in pool.map(read_board, todo):
            label, key = f'{ats.title()}: {name}', f'{ats}:{token}'
            if exc is None:
                jobs.extend(found)
                results.append({'source': label, 'board': key, 'status': 'success', 'count': len(found)})
            else:
                log.warning('%s: %s', label, exc)
                errors.append(f'{label}: {exc}')
                results.append({'source': label, 'board': key, 'status': 'failed', 'count': 0, 'error': str(exc)})
    remote_searches = [x for x in cfg.get('searches', []) if x.get('remote_only', True)]
    for name in feeds.SOURCES:
        if not boards.get(name) or not remote_searches:
            continue
        label = name.title() + ' (remote jobs)'
        if name in paused:
            results.append({'source': label, 'board': name, 'status': 'paused', 'count': 0, 'until': paused[name]})
            continue
        try:
            found = feeds.search(name, remote_searches)
            if found is None:
                continue   # read recently; these sites ask for few requests
            jobs.extend(found)
            results.append({'source': label, 'board': name, 'status': 'success', 'count': len(found)})
        except Exception as exc:
            log.warning('%s: %s', label, exc)
            errors.append(f'{label}: {exc}')
            results.append({'source': label, 'board': name, 'status': 'failed', 'count': 0, 'error': str(exc)})
    for board in ('linkedin', 'indeed'):
        if boards.get(board) and board in paused and cfg.get('searches'):
            results.append({'source': board.title() + ' (all searches)', 'board': board,
                            'status': 'paused', 'count': 0, 'until': paused[board]})
            disabled.add(board)
    li_cfg = cfg.get('linkedin') or {}
    li_search_delay = float(li_cfg.get('search_delay_seconds', 6.0))
    li_max_pages = int(li_cfg.get('max_pages', 2))
    linkedin_called = False
    for search in cfg.get('searches', []):
        for board, module in (('linkedin', linkedin), ('indeed', indeed)):
            if not boards.get(board) or board in disabled:
                continue
            kwargs = dict(posted_within_hours=cfg.get('posted_within_hours', 24),
                          max_results=cfg.get('max_results_per_search', 25),
                          remote_only=bool(search.get('remote_only', False)), max_pages=3)
            if board == 'linkedin':
                kwargs['max_pages'] = li_max_pages
                if linkedin_called and li_search_delay > 0:
                    time.sleep(random.uniform(li_search_delay, li_search_delay * 1.5))
                linkedin_called = True
            elif board == 'indeed':
                kwargs.update(headless=cfg.get('indeed', {}).get('headless', True),
                              domain=cfg.get('indeed', {}).get('domain', 'www.indeed.com'))
            label = f"{board}: {search.get('keywords', '')} @ {search.get('location', '')}"
            try:
                found = module.search(search.get('keywords', ''), search.get('location', ''), **kwargs)
                jobs.extend(found)
                results.append({'source': label, 'board': board, 'status': 'success', 'count': len(found)})
            except Exception as exc:
                message = f'{label}: {exc}'
                log.warning('%s; stopping this board for this run', message)
                results.append({'source': label, 'board': board, 'status': 'failed', 'count': 0, 'error': str(exc)})
                errors.append(message)
                disabled.add(board)
    if not results:
        errors.append('No enabled job sources/searches are configured.')
    elif all(r['status'] == 'paused' for r in results):
        log.info('All sources are paused after recent blocks; nothing to collect this time.')
    return jobs, results, errors


def write_summary(cfg, info):
    out_dir = Path(cfg.get('output', {}).get('dir', 'output'))
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    temp = out_dir / 'last-run.json.tmp'
    temp.write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding='utf-8')
    temp.replace(out_dir / 'last-run.json')


def pipeline(cfg, profile, conn, dry_run=False):
    start = time.monotonic()
    deadline = start + cfg.get('max_runtime_minutes', 25) * 60
    supervisor.apply_overrides(cfg, conn)
    paused = {} if dry_run else supervisor.paused_sources(conn)
    modes, home = work_modes(cfg, profile, conn), str(profile.get('location') or '')
    if dry_run:
        raw, sources, errors = copy.deepcopy(SAMPLE_JOBS), [{'source': 'offline samples', 'status': 'success', 'count': len(SAMPLE_JOBS)}], []
    else:
        last_run = db.last_completed_start(conn)
        if last_run:
            elapsed_hours = math.ceil((time.time() - last_run) / 3600) + 2
            cfg['posted_within_hours'] = min(cfg.get('max_lookback_hours', 168),
                max(cfg.get('posted_within_hours', 48), elapsed_hours))
        discovered = direct.discovered_boards(conn) if cfg.get('direct_links', True) else []
        search_cfg = {**cfg, 'searches': expand_searches(cfg.get('searches'), modes, home)}
        raw, sources, errors = collect_jobs(search_cfg, paused, discovered)
        supervisor.record_sources(conn, sources)
    added = sum(db.save_job(conn, job) for job in raw if job.get('id') and job.get('title'))
    # Scoring treats remote as a hard requirement only when remote is the only choice.
    requirements = {**(profile.get('requirements') or {}), 'needs_remote': modes == ['remote']}
    brain = Brain(cfg, {**profile, 'requirements': requirements})
    brain.examples = supervisor.feedback_examples(conn)
    li_cfg = cfg.get('linkedin') or {}
    li_desc_delay = float(li_cfg.get('description_delay_seconds', 4.0))
    li_max_desc = int(li_cfg.get('max_descriptions_per_run', 10))
    linkedin_unavailable = (
        'linkedin' in paused
        or not cfg.get('boards', {}).get('linkedin', True)
        or any(r.get('board') == 'linkedin' and r.get('status') == 'failed' for r in sources)
    )
    processed, description_failed, linkedin_desc_fetches = 0, linkedin_unavailable, 0
    blacklist = [str(s).lower() for s in cfg.get('blacklist_keywords', [])]
    for job in db.pending_jobs(conn, cfg.get('max_new_jobs_per_run', 35)):
        if time.monotonic() >= deadline:
            errors.append('Run time budget reached; remaining jobs are saved for the next run.')
            break
        title_only = False
        if job['board'] == 'linkedin' and not job.get('description'):
            title_blacklisted = any(term in (job.get('title') or '').lower() for term in blacklist)
            if not description_failed and not title_blacklisted and linkedin_desc_fetches < li_max_desc:
                if linkedin_desc_fetches > 0 and li_desc_delay > 0:
                    time.sleep(random.uniform(li_desc_delay, li_desc_delay * 1.5))
                linkedin_desc_fetches += 1
                try:
                    job['description'] = linkedin.fetch_description(job)
                except Exception as exc:
                    if getattr(exc, 'status_code', None) in (404, 410):
                        job.update(score=0, score_reason='Posting is no longer available', scoring_method='expired')
                        db.save_score(conn, job)
                        processed += 1
                        continue
                    description_failed = True
                    supervisor.record_failure(conn, 'linkedin', str(exc))
                    errors.append(f'LinkedIn descriptions unavailable: {exc}. Jobs are scored from title, company and location for now.')
                    log.warning('%s', errors[-1])
            # Blocked, rate-limited, capped or disabled: judge from title, company and location instead of hiding it.
            title_only = not job.get('description')
        text = (job.get('title', '') + ' ' + (job.get('description') or '')).lower()
        if not mode_allowed(job, modes, home):
            job.update(score=0, score_reason=exclusion_reason(job, modes, home), scoring_method='remote_filter')
        elif any(term in text for term in blacklist):
            job.update(score=0, score_reason='Excluded by configured blacklist', scoring_method='filter')
        else:
            job['score'], job['score_reason'] = brain.score(job)
            job.setdefault('scoring_method', 'ollama' if brain.online else 'keywords')
            if title_only:
                job['scoring_method'] = 'title_only'
                job['score_reason'] = ('Scored from title, company and location (LinkedIn description unavailable). '
                                       + (job.get('score_reason') or ''))[:350]
        db.save_score(conn, job)
        processed += 1
        log.info('Scored %s: %s @ %s', job['score'], job['title'], job['company'])
    if not dry_run and not description_failed:
        # LinkedIn is answering again: read the descriptions of matches that were judged by title alone.
        for job in db.title_only_jobs(conn, cfg.get('min_score', 55), li_max_desc - linkedin_desc_fetches):
            if time.monotonic() >= deadline:
                break
            if linkedin_desc_fetches > 0 and li_desc_delay > 0:
                time.sleep(random.uniform(li_desc_delay, li_desc_delay * 1.5))
            linkedin_desc_fetches += 1
            try:
                job['description'] = linkedin.fetch_description(job)
            except Exception as exc:
                if getattr(exc, 'status_code', None) in (404, 410):
                    job.update(score=0, score_reason='Posting is no longer available', scoring_method='expired')
                    db.save_score(conn, job)
                    continue
                supervisor.record_failure(conn, 'linkedin', str(exc))
                log.warning('LinkedIn descriptions unavailable again: %s', exc)
                break
            job.pop('scoring_method', None)
            if not mode_allowed(job, modes, home):
                job.update(score=0, score_reason=exclusion_reason(job, modes, home), scoring_method='remote_filter')
            else:
                job['score'], job['score_reason'] = brain.score(job)
                job.setdefault('scoring_method', 'ollama' if brain.online else 'keywords')
            db.save_score(conn, job)
            conn.execute('UPDATE jobs SET story_ids=NULL, flourish=NULL WHERE id=?', (job['id'],))   # note follows the full text
            conn.commit()
            log.info('Re-scored with full description %s: %s @ %s', job['score'], job['title'], job['company'])
    if not dry_run and cfg.get('direct_links', True):
        try:
            linked = direct.link_jobs(conn, cfg.get('min_score', 55), deadline=deadline)
            if linked:
                log.info('Found employer-site postings for %d LinkedIn/Indeed matches', linked)
        except Exception as exc:   # links are a convenience; never fail the run
            log.warning('Direct link lookup stopped: %s', exc)
    if brain.online and not dry_run:
        # The local model picks which verified stories each cover note should lead with.
        for job in db.jobs_needing_stories(conn, cfg.get('min_score', 55), cfg.get('max_story_picks', 20)):
            if time.monotonic() >= deadline or not brain.online:
                break
            if not mode_allowed(job, modes, home):
                continue
            ids = brain.choose_stories(job)
            if ids:
                db.save_story_ids(conn, job['id'], ids)
    if brain.online and not dry_run:
        # The local model adds a playful, fact-checked line and P.S. to the note's lead story.
        from job_agent.notes import lead_story
        for job in db.jobs_needing_flourish(conn, cfg.get('min_score', 55), cfg.get('max_story_picks', 20)):
            if time.monotonic() >= deadline or not brain.online:
                break
            if not job.get('added_by_user') and not mode_allowed(job, modes, home):
                continue
            story = lead_story(job, profile)
            if story:
                short = str(profile.get('preferred_name') or str(profile.get('name') or 'the candidate').split()[0])
                extra = brain.flourish(job, story, short)
                db.save_flourish(conn, job['id'], extra if isinstance(extra, dict) else {})
    top = db.undelivered_matches(conn, cfg.get('min_score', 55))
    top = [job for job in top if mode_allowed(job, modes, home)]
    if top and brain.online and not dry_run:
        context = news.fetch_context(cfg)
        if context:
            cfg['writing_context'] = context
            brain.writing_context = context
        for job in top[:cfg.get('max_cover_letters', 5)]:
            if time.monotonic() >= deadline:
                errors.append('Letter generation stopped at the run time budget.')
                break
            if not job.get('cover_letter'):
                log.info('Drafting note: %s @ %s', job['title'], job['company'])
                job['cover_letter'] = brain.cover_letter(job)
                db.save_letter(conn, job)
    successful_sources = sum(r['status'] == 'success' for r in sources)
    all_paused = bool(sources) and all(r['status'] == 'paused' for r in sources)
    status = ('dry_run' if dry_run else 'idle' if all_paused and not errors
              else 'failed' if not successful_sources else 'degraded' if errors else 'success')
    info = dict(status=status, sample=dry_run, collected=len(raw), new_jobs=added,
                processed=processed, matched=len(top), queued=db.pending_count(conn),
                letters=sum(bool(j.get('cover_letter')) for j in top),
                job_ids=[j['id'] for j in top],
                scoring='ollama' if brain.online else 'keywords', errors=errors,
                source_results=sources, finished_at=dt.datetime.now().astimezone().isoformat(),
                elapsed_seconds=round(time.monotonic()-start, 1))
    if cfg.get('writing_context'):
        info['writing_context'] = cfg['writing_context']
    if not dry_run:
        review = supervisor.review(conn, cfg, info, brain)
        if review:
            info['supervisor'] = {'summary': review['summary'], 'method': review['method']}
    path = digest.build(top, cfg, run_info=info)
    info['digest'] = str(path.resolve())
    write_summary(cfg, info)
    # Only consume matches after both artifacts are safely written.
    db.mark_delivered(conn, top)
    log.info('Run %s: %d matches, %d letters, %d queued. Digest: %s',
             status, len(top), info['letters'], info['queued'], path)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dry-run', action='store_true', help='offline samples in a temporary DB; output/demo only')
    ap.add_argument('--no-browser', action='store_true', help='do not open the report')
    ap.add_argument('--daily', action='store_true', help='skip after a completed run today; force headless collection')
    ap.add_argument('--mark-applied', metavar='JOB_ID', help='record an application you submitted yourself')
    args = ap.parse_args(argv)
    configure_logging()
    try:
        cfg, profile = load_yaml('config.yaml'), load_yaml('profile.yaml')
        if not args.dry_run and not args.mark_applied and not onboarding.profile_ready(profile):
            log.info('No profile yet; open the app (Launchpad) to complete setup first.')
            return 0
        if args.daily:
            cfg.setdefault('indeed', {})['headless'] = True
        if args.dry_run:
            cfg.setdefault('ollama', {})['enabled'] = False
            cfg.setdefault('news', {})['enabled'] = False
            cfg.setdefault('output', {})['dir'] = str(ROOT / 'output' / 'demo')
        if args.mark_applied:
            conn = db.connect()
            try:
                changed = db.mark_applied(conn, args.mark_applied)
                log.info('Application marked: %s' if changed else 'Unknown job ID: %s', args.mark_applied)
                return 0 if changed else 1
            finally:
                conn.close()
        with run_lock(ROOT / ('demo.lock' if args.dry_run else 'agent.lock')):
            conn = db.connect(':memory:' if args.dry_run else None)
            try:
                day = dt.datetime.now().astimezone().date().isoformat()
                if args.daily and not args.dry_run and db.completed_today(conn, day):
                    log.info('Already completed a run on %s; skipping.', day)
                    return 0
                run_id = db.start_run(conn, day)
                try:
                    info = pipeline(cfg, profile, conn, args.dry_run)
                except Exception as exc:
                    info = {'status': 'failed', 'errors': [str(exc)], 'finished_at': dt.datetime.now().astimezone().isoformat()}
                    db.finish_run(conn, run_id, info)
                    write_summary(cfg, info)
                    raise
                db.finish_run(conn, run_id, info)
                if cfg.get('output', {}).get('open_in_browser', True) and not (args.no_browser or args.daily):
                    webbrowser.open(Path(info['digest']).as_uri())
                return 1 if info['status'] == 'failed' else 0
            finally:
                conn.close()
    except AlreadyRunning as exc:
        log.info('%s; skipping.', exc)
        return 0
    except Exception:
        log.exception('Job agent failed')
        return 1


if __name__ == '__main__':
    sys.exit(main())

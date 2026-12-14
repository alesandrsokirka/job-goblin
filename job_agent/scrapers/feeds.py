"""Remote-job sites with public APIs meant for sharing their listings: Remotive and Himalayas.

Both are remote-only. Each job links back to the site's own page and says where it came from.
Remotive asks for at most four API calls a day, so it is read once every six hours.
"""
import datetime as dt
import html
import json
import re
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from job_agent.scrapers.greenhouse import title_matches

HEADERS = {'User-Agent': 'PersonalJobAgent/2.2'}
STATE = Path(__file__).resolve().parents[2] / 'output' / 'feed-times.json'
EVERY = {'remotive': 6 * 3600, 'himalayas': 2 * 3600, 'jobicy': 4 * 3600}
US_OK = re.compile(r'\b(usa?|united states|u\.s\.|americas|north america|worldwide|anywhere|global)\b', re.I)


def _due(name, now=None):
    try:
        last = json.loads(STATE.read_text(encoding='utf-8')).get(name, 0)
    except (OSError, ValueError):
        last = 0
    return (now or time.time()) - last >= EVERY[name]


def _mark(name):
    try:
        data = json.loads(STATE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    data[name] = time.time()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(data), encoding='utf-8')


def _text(markup):
    return BeautifulSoup(html.unescape(markup or ''), 'html.parser').get_text('\n', strip=True)


def _us_location(places):
    places = [p for p in places if p]
    return not places or any(US_OK.search(p) for p in places)


def remotive(searches):
    response = requests.get('https://remotive.com/api/remote-jobs', params={'category': 'data', 'limit': 150},
                            headers=HEADERS, timeout=(5, 30))
    response.raise_for_status()
    jobs = []
    for item in response.json().get('jobs') or []:
        title, where = item.get('title') or '', item.get('candidate_required_location') or ''
        if not item.get('id') or not title_matches(title, searches) or not _us_location([where]):
            continue
        salary = f"\nPay: {item['salary']}" if item.get('salary') else ''
        jobs.append({'id': f"remotive:{item['id']}", 'board': 'remotive', 'title': title,
                     'company': item.get('company_name') or '', 'location': f'Remote - {where or "Worldwide"}',
                     'url': item.get('url') or '', 'posted': f"Published {str(item.get('publication_date'))[:10]} (via Remotive)",
                     'description': _text(item.get('description')) + salary + '\nThis is a fully remote position.'})
    return jobs


def himalayas(searches):
    jobs, seen = [], set()
    for search in searches:
        keywords = (search.get('keywords') or '').strip()
        if not keywords or keywords.lower() in seen:
            continue
        seen.add(keywords.lower())
        response = requests.get('https://himalayas.app/jobs/api/search', params={'q': keywords},
                                headers=HEADERS, timeout=(5, 30))
        response.raise_for_status()
        for item in response.json().get('jobs') or []:
            title, link = item.get('title') or '', item.get('applicationLink') or item.get('guid') or ''
            places = item.get('locationRestrictions') or []
            if not link.startswith('https://') or not title_matches(title, searches) or not _us_location(places):
                continue
            published = item.get('pubDate')
            posted = dt.datetime.fromtimestamp(int(published), dt.timezone.utc).date().isoformat() if str(published).isdigit() else ''
            pay = ''
            if item.get('minSalary') and item.get('maxSalary') and (item.get('currency') or 'USD') == 'USD':
                pay = f"\nPay: ${int(item['minSalary']):,} - ${int(item['maxSalary']):,} per year"
            jobs.append({'id': 'himalayas:' + link.rstrip('/').rsplit('/', 3)[-3] + ':' + link.rstrip('/').rsplit('/', 1)[-1],
                         'board': 'himalayas', 'title': title, 'company': item.get('companyName') or '',
                         'location': 'Remote - ' + (', '.join(places) or 'Worldwide'), 'url': link,
                         'posted': f'Published {posted} (via Himalayas)' if posted else 'Via Himalayas',
                         'description': _text(item.get('description')) + pay + '\nThis is a fully remote position.'})
    return jobs


def jobicy(searches):
    response = requests.get('https://jobicy.com/api/v2/remote-jobs', params={'count': 50, 'geo': 'usa'},
                            headers=HEADERS, timeout=(5, 30))
    response.raise_for_status()
    jobs = []
    for item in response.json().get('jobs') or []:
        title, link = item.get('jobTitle') or '', item.get('url') or ''
        geo = item.get('jobGeo') or ''
        if not item.get('id') or not link.startswith('https://') or not title_matches(title, searches) or not _us_location([geo]):
            continue
        pay = ''
        smin, smax = item.get('salaryMin'), item.get('salaryMax')
        if isinstance(smin, (int, float)) and isinstance(smax, (int, float)) and smin > 0 and smax >= smin and \
                str(item.get('salaryCurrency') or 'USD').upper() == 'USD':
            pay = f"\nPay: ${int(smin):,} - ${int(smax):,} per year"
        body = _text(item.get('jobDescription') or item.get('jobExcerpt'))
        jobs.append({'id': f"jobicy:{item['id']}", 'board': 'jobicy', 'title': title,
                     'company': item.get('companyName') or '', 'location': f'Remote - {geo or "USA"}',
                     'url': link, 'posted': f"Published {str(item.get('pubDate') or '')[:10]} (via Jobicy)",
                     'description': body + pay + '\nThis is a fully remote position.'})
    return jobs


SOURCES = {'remotive': remotive, 'himalayas': himalayas, 'jobicy': jobicy}


def search(name, searches, force=False):
    """Jobs from one feed, or None when it was read recently enough (their limits, not ours)."""
    if not force and not _due(name):
        return None
    jobs = SOURCES[name](searches)
    _mark(name)
    return jobs

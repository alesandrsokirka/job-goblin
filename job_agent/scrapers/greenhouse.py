"""Read public employer job boards using Greenhouse's documented GET API."""
import html
import re
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup
from job_agent.remote import confirmed_remote, remote_required


def location_matches(location, searches, description=''):
    value = location.lower()
    if remote_required({'searches': searches}):
        if not confirmed_remote({'location': location, 'description': description}):
            return False
    cities = [s.get('location', '').split(',')[0].strip().lower() for s in searches]
    if any(city and re.search(r'\b' + re.escape(city) + r'\b', value) for city in cities):
        return True
    if value.strip() in {'us', 'u.s.', 'usa', 'united states', 'united states of america'}:
        return True  # Country-only locations: details and scoring decide fit.
    return 'remote' in value and bool(re.search(
        r'\b(united states|u\.?s\.?a?|worldwide|global|anywhere|north america|americas|n?amer)\b', value))


TITLE_ALIASES = {
    'data engineer': ('data platform engineer', 'data infrastructure engineer', 'etl developer',
                      'etl engineer', 'data warehouse engineer', 'data pipeline engineer',
                      'engineer data platform', 'engineer data infrastructure', 'engineer data pipelines'),
    'data analyst': ('reporting analyst', 'product analyst', 'analytics analyst', 'analyst data analytics',
                     'analyst data science and analytics', 'analyst business analytics', 'sql analyst'),
    'bi analyst': ('bi developer', 'bi engineer', 'power bi developer', 'power bi analyst'),
    'database operations analyst': ('database analyst', 'sql developer', 'database developer'),
    'automation engineer': ('process automation developer', 'workflow automation engineer'),
}


def title_matches(title, searches):
    terms = [s.get('keywords', '').lower().strip() for s in searches]
    terms += [alias for term in terms for alias in TITLE_ALIASES.get(term, ())]
    terms += ['analytics engineer', 'business intelligence']
    normalized = ' '.join(re.findall(r'\w+', title.lower()))
    return not re.search(r'\b(intern|internship)\b', normalized) and any(
        term and (term in title.lower() or (' ' + term) in (' ' + normalized)) for term in terms)


def search_board(token, company, searches, max_results=50):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', token):
        raise ValueError('Invalid Greenhouse board token')
    url = f'https://boards-api.greenhouse.io/v1/boards/{token}/jobs'
    headers = {'User-Agent': 'PersonalJobAgent/2.0'}
    response = requests.get(url, timeout=(5, 30), headers=headers)   # titles only: small and fast
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get('jobs'), list):
        raise ValueError(f'{company}: unexpected public job board response')
    for item in payload['jobs']:
        if title_matches(item.get('title') or '', searches) and item.get('id') and 'content' not in item:
            try:   # full text only for the roles that could match
                detail = requests.get(f"{url}/{int(item['id'])}", timeout=(5, 30), headers=headers)
                if detail.ok:
                    item['content'] = (detail.json() or {}).get('content') or ''
            except (requests.RequestException, ValueError):
                pass
    jobs = []
    # First run includes all matching open roles; future runs deduplicate IDs.
    for item in sorted(payload['jobs'], key=lambda j: j.get('updated_at') or '', reverse=True):
        title = item.get('title') or ''
        location = (item.get('location') or {}).get('name') or ''
        if not title_matches(title, searches):
            continue
        description = BeautifulSoup(html.unescape(item.get('content') or ''), 'html.parser').get_text('\n', strip=True)
        if not location_matches(location, searches, description):
            continue
        link = item.get('absolute_url') or ''
        parsed = urlsplit(link)
        if not item.get('id') or parsed.scheme != 'https' or not parsed.hostname:
            continue
        published = item.get('first_published')
        updated = item.get('updated_at')
        date_label = f'Published {published[:10]}' if published else f'Updated {updated[:10]}' if updated else 'Open role; date unavailable'
        description = BeautifulSoup(html.unescape(item.get('content') or ''), 'html.parser').get_text('\n', strip=True)
        jobs.append({'id': f'greenhouse:{token}:{item["id"]}', 'board': 'greenhouse',
                     'title': title, 'company': company, 'location': location,
                     'url': link, 'posted': date_label, 'description': description})
        if len(jobs) >= max_results:
            break
    return jobs

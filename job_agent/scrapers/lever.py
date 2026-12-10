"""Read public employer job boards through Lever's documented postings API."""
import datetime as dt
import re
from urllib.parse import urlsplit

import requests

from job_agent.scrapers.greenhouse import location_matches, title_matches

API = 'https://api.lever.co/v0/postings/{token}'
HEADERS = {'User-Agent': 'PersonalJobAgent/2.1'}


def fetch(token):
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+', token):
        raise ValueError('Invalid Lever company id')
    response = requests.get(API.format(token=token), params={'mode': 'json'}, timeout=(5, 30), headers=HEADERS)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, list):
        raise ValueError('unexpected Lever response')
    return payload


def _location(item):
    categories = item.get('categories') or {}
    places = categories.get('allLocations') or [categories.get('location') or '']
    location = '; '.join(p for p in places if p)
    if item.get('country') == 'US' and 'united states' not in location.lower():
        location = (location + '; United States').strip('; ')
    if item.get('workplaceType') == 'remote' and 'remote' not in location.lower():
        location = 'Remote - ' + (location or 'Unspecified')
    return location


def _description(item):
    parts = [item.get('descriptionPlain') or '']
    for block in item.get('lists') or []:
        text = re.sub(r'<[^>]+>', '\n', block.get('content') or '')
        parts.append((block.get('text') or '') + '\n' + text)
    parts.append(item.get('additionalPlain') or '')
    pay = item.get('salaryRange') or {}
    if pay.get('min') and pay.get('max') and (pay.get('currency') or 'USD') == 'USD':
        unit = 'per hour' if 'hour' in str(pay.get('interval', '')).lower() else 'per year'
        parts.append(f"Pay: ${pay['min']:,} - ${pay['max']:,} {unit}")
    if item.get('workplaceType') == 'remote':
        parts.append('This is a fully remote position.')
    return re.sub(r'\n\s*\n+', '\n', '\n'.join(p for p in parts if p)).strip()


def convert(token, company, item):
    link = item.get('hostedUrl') or ''
    if not item.get('id') or urlsplit(link).scheme != 'https':
        return None
    created = item.get('createdAt')
    posted = ('Published ' + dt.datetime.fromtimestamp(created / 1000, dt.timezone.utc).date().isoformat()
              if isinstance(created, (int, float)) else 'Open role; date unavailable')
    return {'id': f'lever:{token}:{item["id"]}', 'board': 'lever', 'title': item.get('text') or '',
            'company': company, 'location': _location(item), 'url': link, 'posted': posted,
            'description': _description(item)}


def search_board(token, company, searches, max_results=50):
    jobs = []
    for item in fetch(token):
        job = convert(token, company, item)
        if not job or not title_matches(job['title'], searches):
            continue
        if item.get('workplaceType') == 'hybrid' or not location_matches(job['location'], searches, job['description']):
            continue
        jobs.append(job)
        if len(jobs) >= max_results:
            break
    return jobs

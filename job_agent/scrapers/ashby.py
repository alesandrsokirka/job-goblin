"""Read public employer job boards through Ashby's documented job-board API."""
import re
from urllib.parse import urlsplit

import requests

from job_agent.scrapers.greenhouse import location_matches, title_matches

API = 'https://api.ashbyhq.com/posting-api/job-board/{token}'
HEADERS = {'User-Agent': 'PersonalJobAgent/2.1'}


def fetch(token):
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+', token):
        raise ValueError('Invalid Ashby board name')
    response = requests.get(API.format(token=token), params={'includeCompensation': 'true'},
                            timeout=(5, 30), headers=HEADERS)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get('jobs'), list):
        raise ValueError('unexpected Ashby response')
    return payload['jobs']


def _location(item):
    places = [item.get('location') or ''] + [(s or {}).get('location') or '' for s in item.get('secondaryLocations') or []]
    location = '; '.join(dict.fromkeys(p for p in places if p))
    remote = item.get('isRemote') or str(item.get('workplaceType') or '').lower() == 'remote'
    if remote and 'remote' not in location.lower():
        location = 'Remote - ' + (location or 'Unspecified')
    return location


def convert(token, company, item):
    link = item.get('jobUrl') or ''
    if not item.get('id') or urlsplit(link).scheme != 'https' or item.get('isListed') is False:
        return None
    description = item.get('descriptionPlain') or ''
    pay = (item.get('compensation') or {}).get('compensationTierSummary')
    if pay:
        description += '\nCompensation: ' + pay
    if item.get('isRemote') or str(item.get('workplaceType') or '').lower() == 'remote':
        description += '\nThis is a fully remote position.'
    published = str(item.get('publishedAt') or '')[:10]
    return {'id': f'ashby:{token}:{item["id"]}', 'board': 'ashby', 'title': item.get('title') or '',
            'company': company, 'location': _location(item), 'url': link,
            'posted': f'Published {published}' if published else 'Open role; date unavailable',
            'description': description.strip()}


def search_board(token, company, searches, max_results=50):
    jobs = []
    for item in fetch(token):
        job = convert(token, company, item)
        if not job or not title_matches(job['title'], searches):
            continue
        if str(item.get('workplaceType') or '').lower() == 'hybrid' or \
                not location_matches(job['location'], searches, job['description']):
            continue
        jobs.append(job)
        if len(jobs) >= max_results:
            break
    return jobs

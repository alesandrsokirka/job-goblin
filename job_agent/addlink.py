"""Turn a job link the person pasted into a job: LinkedIn, Greenhouse, Lever, Ashby or any careers page.

This reads one public page per link, on the person's request. It never signs in anywhere.
"""
import html
import ipaddress
import json
import re
import socket
from urllib.parse import parse_qs, urlsplit

import requests
from bs4 import BeautifulSoup

from job_agent.catalog import CATALOG
from job_agent.scrapers import ashby, lever, linkedin

HEADERS = {'User-Agent': 'Mozilla/5.0 (PersonalJobAgent/2.2; one page on request)'}
NAMES = {(ats, token): name for ats, token, name in CATALOG}


class LinkError(ValueError):
    pass


def _text(markup):
    return BeautifulSoup(html.unescape(markup or ''), 'html.parser').get_text('\n', strip=True)


def _public(url):
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname:
        raise LinkError('Paste a full https:// link to the job posting')
    try:
        for info in socket.getaddrinfo(parts.hostname, 443):
            address = ipaddress.ip_address(info[4][0])
            if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
                raise LinkError('That link points to a private network address')
    except socket.gaierror:
        raise LinkError('That website could not be found; check the link')


def _name(ats, token):
    return NAMES.get((ats, token)) or token.replace('-', ' ').title()


def from_linkedin(job_id):
    try:
        response = linkedin._get(f'https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}')
    except linkedin.SourceError as exc:
        if getattr(exc, 'status_code', None) in (404, 410):
            raise LinkError('LinkedIn says this posting no longer exists')
        raise LinkError(f'{exc} Try again later, or paste the link from the company\'s own careers page.')
    soup = BeautifulSoup(response.text, 'html.parser')
    linkedin._check_page(soup)
    pick = lambda *sel: next((e.get_text(' ', strip=True) for s in sel for e in [soup.select_one(s)] if e), '')
    title = pick('.top-card-layout__title', 'h2.topcard__title', 'h1')
    if not title:
        raise LinkError('LinkedIn did not show this posting (it may be closed). Try the company\'s own link.')
    body = soup.select_one('.show-more-less-html__markup')
    return {'id': f'linkedin:{job_id}', 'board': 'linkedin', 'title': title,
            'company': pick('.topcard__org-name-link', '.topcard__flavor a', '.topcard__flavor'),
            'location': pick('.topcard__flavor--bullet'), 'url': f'https://www.linkedin.com/jobs/view/{job_id}/',
            'posted': 'Added from your link', 'description': body.get_text('\n', strip=True) if body else ''}


def from_greenhouse(token, job_id):
    base = f'https://boards-api.greenhouse.io/v1/boards/{token}'
    response = requests.get(f'{base}/jobs/{job_id}', headers=HEADERS, timeout=(5, 30))
    if response.status_code == 404:
        raise LinkError('This Greenhouse posting is closed or the link is wrong')
    response.raise_for_status()
    item = response.json()
    try:
        company = requests.get(base, headers=HEADERS, timeout=(5, 15)).json().get('name') or _name('greenhouse', token)
    except (requests.RequestException, ValueError):
        company = _name('greenhouse', token)
    return {'id': f'greenhouse:{token}:{item["id"]}', 'board': 'greenhouse', 'title': item.get('title') or '',
            'company': company, 'location': (item.get('location') or {}).get('name') or '',
            'url': item.get('absolute_url') or '', 'posted': 'Added from your link', 'description': _text(item.get('content'))}


def from_lever(token, job_id):
    response = requests.get(f'https://api.lever.co/v0/postings/{token}/{job_id}', params={'mode': 'json'},
                            headers=HEADERS, timeout=(5, 30))
    if response.status_code == 404:
        raise LinkError('This Lever posting is closed or the link is wrong')
    response.raise_for_status()
    job = lever.convert(token, _name('lever', token), response.json())
    if not job:
        raise LinkError('This Lever posting could not be read')
    return job


def from_ashby(token, job_id):
    for item in ashby.fetch(token):
        if item.get('id') == job_id:
            job = ashby.convert(token, _name('ashby', token), item)
            if job:
                return job
    raise LinkError('This Ashby posting is closed or the link is wrong')


def from_page(url):
    """Any careers page: most publish a schema.org JobPosting for search engines."""
    _public(url)
    response = requests.get(url, headers=HEADERS, timeout=(5, 30))
    if response.status_code in (401, 403, 429):
        raise LinkError('That site would not show the page to the app. Open it yourself and try the company\'s own link.')
    response.raise_for_status()
    soup = BeautifulSoup(response.text, 'html.parser')
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or '')
        except ValueError:
            continue
        for item in (data if isinstance(data, list) else data.get('@graph', [data]) if isinstance(data, dict) else []):
            if isinstance(item, dict) and item.get('@type') in ('JobPosting', ['JobPosting']) and item.get('title'):
                org = item.get('hiringOrganization') or {}
                places = item.get('jobLocation') or []
                places = places if isinstance(places, list) else [places]
                location = '; '.join(filter(None, (', '.join(filter(None, [
                    ((p or {}).get('address') or {}).get('addressLocality'),
                    ((p or {}).get('address') or {}).get('addressRegion')])) for p in places if isinstance(p, dict))))
                if str(item.get('jobLocationType', '')).upper() == 'TELECOMMUTE':
                    location = 'Remote - ' + (location or 'Unspecified')
                description = _text(item.get('description'))
                if str(item.get('jobLocationType', '')).upper() == 'TELECOMMUTE':
                    description += '\nThis is a fully remote position.'
                return {'title': _text(item['title']), 'company': org.get('name', '') if isinstance(org, dict) else str(org),
                        'location': location, 'description': description}
    title = soup.find('meta', property='og:title') or soup.title
    title = (title.get('content') if title and title.name == 'meta' else title.get_text(' ', strip=True) if title else '').strip()
    if not title:
        raise LinkError('No job posting was found at that link')
    site = soup.find('meta', property='og:site_name')
    body = soup.find('main') or soup.body
    return {'title': title[:200], 'company': site.get('content', '') if site else urlsplit(url).hostname,
            'location': '', 'description': body.get_text('\n', strip=True)[:15000] if body else ''}


def job_from_link(url):
    url = str(url or '').strip()
    parts = urlsplit(url)
    host, path = (parts.hostname or '').lower(), [p for p in parts.path.split('/') if p]
    if parts.scheme not in ('http', 'https') or not host:
        raise LinkError('Paste a full link to the job posting, starting with https://')
    if host.endswith('linkedin.com'):
        found = re.search(r'/jobs/view/(?:[^/]*-)?(\d{6,})', parts.path) or re.fullmatch(r'(\d{6,})', (parse_qs(parts.query).get('currentJobId') or [''])[0])
        if not found:
            raise LinkError('Open the job on LinkedIn and copy the link of the posting itself (…/jobs/view/…)')
        return from_linkedin(found.group(1))
    if host.endswith('greenhouse.io'):
        gh_id = (parse_qs(parts.query).get('gh_jid') or [''])[0] or next((p for p in reversed(path) if p.isdigit()), '')
        token = (parse_qs(parts.query).get('for') or [''])[0] or (path[0] if path and path[0] != 'embed' else '')
        if gh_id and re.fullmatch(r'[\w-]+', token or ''):
            return from_greenhouse(token, gh_id)
    if host == 'jobs.lever.co' and len(path) >= 2:
        return from_lever(path[0], path[1])
    if host == 'jobs.ashbyhq.com' and len(path) >= 2:
        return from_ashby(path[0], path[1])
    if host in ('jobs.lever.co', 'jobs.ashbyhq.com') or host.endswith('greenhouse.io'):
        raise LinkError('That is a list of jobs. Open one job and copy its link')
    if parts.scheme != 'https':
        url = 'https://' + url.split('://', 1)[1]
    found = from_page(url)
    key = re.sub(r'[^a-z0-9]+', '-', (host + parts.path).lower()).strip('-')[:120]
    return {'id': f'web:{key}', 'board': 'web', 'url': url, 'posted': 'Added from your link', **found}

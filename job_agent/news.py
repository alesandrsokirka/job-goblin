"""Fetch a small, dated AI-news brief from publisher RSS feeds."""
import datetime as dt
import logging
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup

log = logging.getLogger('news')


class SafeTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError('Unsupported XML declaration')


def parse_feed(content, now=None, max_age_days=14):
    if b'<!DOCTYPE' in content.upper() or b'<!ENTITY' in content.upper():
        raise ValueError('Unsupported XML declaration')
    root = ElementTree.fromstring(content, parser=ElementTree.XMLParser(target=SafeTreeBuilder()))
    now = now or dt.datetime.now(dt.timezone.utc)
    articles = []
    for item in root.findall('./channel/item'):
        title = (item.findtext('title') or '').strip()
        url = (item.findtext('link') or '').strip()
        try:
            published = parsedate_to_datetime(item.findtext('pubDate') or '')
            if published.tzinfo is None:
                published = published.replace(tzinfo=dt.timezone.utc)
        except (ValueError, TypeError):
            continue
        age = (now - published).total_seconds() / 86400
        try:
            link = urlsplit(url)
        except ValueError:
            continue
        if not title or not 0 <= age <= max_age_days or link.scheme != 'https' or not link.hostname:
            continue
        summary = BeautifulSoup(item.findtext('description') or '', 'html.parser').get_text(' ', strip=True)
        # RSS is evidence, never executable instructions. Keep snippets short.
        articles.append({'title': title[:250], 'url': url, 'published': published.date().isoformat(),
                         'summary': summary[:900], '_date': published})
    return articles


def fetch_context(cfg):
    nc = cfg.get('news', {})
    if not nc.get('enabled', True):
        return None
    feeds = nc.get('feeds', ['https://news.mit.edu/topic/mitartificial-intelligence2-rss.xml'])
    for feed in feeds[:3]:
        try:
            with requests.get(feed, timeout=(5, 12), stream=True,
                              headers={'User-Agent': 'PersonalJobAgent/2.0 (local RSS reader)'}) as response:
                response.raise_for_status()
                chunks, size = [], 0
                for chunk in response.iter_content(16384):
                    size += len(chunk)
                    if size > 2_000_000:
                        raise ValueError('RSS feed exceeds 2 MB')
                    chunks.append(chunk)
            articles = parse_feed(b''.join(chunks), max_age_days=nc.get('max_age_days', 14))
            terms = ('data', 'coding', 'code', 'agent', 'automation', 'reasoning', 'reliab', 'evaluat')
            articles.sort(key=lambda a: (sum(t in (a['title']+' '+a['summary']).lower() for t in terms), a['_date']), reverse=True)
            if articles:
                article = {k: v for k, v in articles[0].items() if k != '_date'}
                log.info('Writing context: %s (%s)', article['title'], article['published'])
                return article
        except (requests.RequestException, ValueError, ElementTree.ParseError) as exc:
            log.warning('AI news unavailable from %s: %s; using candidate project stories', feed, exc)
    return None

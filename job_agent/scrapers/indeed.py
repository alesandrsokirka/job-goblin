"""Read-only Indeed search. Verification pages stop the source, without bypasses."""

import logging
import math
import random
import time
import urllib.parse
from pathlib import Path

log = logging.getLogger("indeed")
PROFILE_DIR = Path(__file__).resolve().parent.parent.parent / ".browser-profile"


class SourceError(RuntimeError):
    """A source could not complete the requested search."""


def _build_url(domain, keywords, location, posted_within_hours, start, remote_only):
    params = {
        "q": keywords, "l": location,
        "fromage": max(1, math.ceil(posted_within_hours / 24)),
        "start": start, "sort": "date",
    }
    if remote_only:
        params["sc"] = "0kf:attr(DSQF7);"
    return f"https://{domain}/jobs?" + urllib.parse.urlencode(params)


def search(keywords: str, location: str, posted_within_hours: int = 24,
           max_results: int = 25, remote_only: bool = False,
           headless: bool = False, domain: str = "www.indeed.com",
           max_pages: int = 10) -> list[dict]:
    if max_results <= 0:
        return []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SourceError("Indeed needs Playwright and Chromium; install the project requirements and run python -m playwright install chromium.") from exc

    jobs, seen = [], set()
    page_limit = max(1, min(int(max_pages), 20))
    try:
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(PROFILE_DIR), headless=headless,
                viewport={"width": 1280, "height": 900}, timeout=30000,
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.set_default_timeout(10000)
                for page_index in range(page_limit):
                    response = page.goto(
                        _build_url(domain, keywords, location, posted_within_hours,
                                   page_index * 10, remote_only),
                        wait_until="domcontentloaded", timeout=45000,
                    )
                    if response is not None and response.status >= 400:
                        raise SourceError(f"Indeed returned HTTP {response.status}; search stopped.")
                    page.wait_for_timeout(int(random.uniform(2000, 3000)))
                    if _looks_blocked(page):
                        raise SourceError("Indeed requires verification; this source was skipped. Review it manually in your browser.")
                    cards = page.query_selector_all("div.job_seen_beacon")
                    if not cards:
                        empty = page.query_selector(".jobsearch-NoResult-messageContainer, .jobsearch-NoResult-message")
                        body = page.locator("body").inner_text(timeout=5000).lower()
                        if empty or any(term in body for term in (
                            "did not match any jobs", "no jobs found", "no results found"
                        )):
                            break
                        raise SourceError("Indeed returned an unexpected page with no job cards.")
                    before = len(jobs)
                    parsed = 0
                    for card in cards:
                        job = _parse_card(card, domain)
                        if not job:
                            continue
                        parsed += 1
                        if job["id"] in seen:
                            continue
                        seen.add(job["id"])
                        jobs.append(job)
                        if len(jobs) >= max_results:
                            break
                    if not parsed:
                        raise SourceError("Indeed job cards could not be parsed; the page layout may have changed.")
                    if len(jobs) == before or len(jobs) >= max_results:
                        break
                    if not page.query_selector('a[data-testid="pagination-page-next"]'):
                        break
                    if page_index + 1 < page_limit:
                        time.sleep(random.uniform(1.5, 3.0))
            finally:
                context.close()
    except SourceError:
        raise
    except Exception as exc:
        raise SourceError(f"Indeed browser/search failed: {exc}") from exc
    log.info("Indeed '%s' @ '%s': %d jobs", keywords, location, len(jobs))
    return jobs


def _looks_blocked(page) -> bool:
    title = (page.title() or "").lower()
    if any(marker in title for marker in (
        "just a moment", "verification", "security check", "denied", "additional verification"
    )):
        return True
    return page.query_selector(
        '#challenge-running, #challenge-stage, iframe[src*="challenges.cloudflare.com"], '
        'iframe[src*="recaptcha"], iframe[src*="hcaptcha"]'
    ) is not None


def _parse_card(card, domain) -> dict | None:
    try:
        title_element = card.query_selector("h2.jobTitle a, a.jcs-JobTitle")
        if not title_element:
            return None
        job_key = title_element.get_attribute("data-jk") or ""
        if not job_key:
            href = title_element.get_attribute("href") or ""
            job_key = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query).get("jk", [""])[0]
        if not job_key:
            return None

        def text(selector):
            element = card.query_selector(selector)
            return element.inner_text().strip() if element else ""

        return {
            "id": f"indeed:{job_key}", "board": "indeed",
            "title": title_element.inner_text().strip(),
            "company": text('span[data-testid="company-name"]'),
            "location": text('div[data-testid="text-location"]'),
            "url": f"https://{domain}/viewjob?" + urllib.parse.urlencode({"jk": job_key}),
            "posted": text('span[data-testid="myJobsStateDate"]'),
            "description": text('div[data-testid="belowJobSnippet"], div.job-snippet'),
        }
    except Exception:
        log.debug("Could not parse an Indeed card", exc_info=True)
        return None

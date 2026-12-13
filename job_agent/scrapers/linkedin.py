"""Read-only LinkedIn guest search with bounded pagination and explicit failures."""

import logging
import random
import re
import time
from urllib.parse import quote, urlsplit

import requests
from bs4 import BeautifulSoup

log = logging.getLogger("linkedin")

GUEST_SEARCH = (
    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    "?keywords={kw}&location={loc}&f_TPR=r{seconds}&start={start}"
)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JobAgent/2.0",
    "Accept-Language": "en-US,en;q=0.9",
}


class SourceError(RuntimeError):
    """A source could not complete the requested search."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def _job_id_from_urn(card) -> str | None:
    # The URN normally belongs to the nested base-card div, not its li wrapper.
    nodes = [card, *card.select("[data-entity-urn]")]
    for node in nodes:
        match = re.search(r"jobPosting:(\d+)", node.get("data-entity-urn") or "")
        if match:
            return match.group(1)
    link = card.select_one("a.base-card__full-link")
    if link and link.get("href"):
        path = urlsplit(link["href"]).path.rstrip("/")
        match = re.search(r"(?:-|/)(\d+)$", path)
        if match:
            return match.group(1)
    return None


def _get(url: str):
    try:
        response = requests.get(url, headers=HEADERS, timeout=(10, 30))
    except requests.RequestException as exc:
        raise SourceError(f"LinkedIn request failed: {exc}") from exc
    if response.status_code == 429:
        raise SourceError("LinkedIn rate limit (HTTP 429); wait until a later run.", 429)
    if response.status_code != 200:
        raise SourceError(f"LinkedIn returned HTTP {response.status_code}.", response.status_code)
    destination = getattr(response, "url", "")
    if isinstance(destination, str) and any(
        marker in destination.lower() for marker in ("/authwall", "/checkpoint", "/login")
    ):
        raise SourceError("LinkedIn requires sign-in or verification; search stopped.")
    return response


def _check_page(soup):
    title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
    if any(marker in title for marker in
           ("sign in", "security verification", "just a moment", "access denied")):
        raise SourceError("LinkedIn requires sign-in or verification; search stopped.")


def _remote_label(location, remote_only):
    """LinkedIn's own Remote filter (f_WT=2) already chose these; keep that fact with the job."""
    if remote_only and "remote" not in location.lower():
        return ("Remote - " + location).strip(" -")
    return location


def search(keywords: str, location: str, posted_within_hours: int = 24,
           max_results: int = 25, remote_only: bool = False,
           max_pages: int = 10) -> list[dict]:
    """Collect unique postings; a failed search raises instead of looking empty."""
    if max_results <= 0:
        return []
    jobs, seen = [], set()
    seconds = max(1, int(posted_within_hours * 3600))
    page_limit = max(1, min(int(max_pages), 20))
    for page_index in range(page_limit):
        url = GUEST_SEARCH.format(
            kw=quote(keywords), loc=quote(location), seconds=seconds,
            start=page_index * 25,
        )
        if remote_only:
            url += "&f_WT=2"
        response = _get(url)
        if not response.text.strip():
            break
        soup = BeautifulSoup(response.text, "html.parser")
        _check_page(soup)
        cards = soup.select("li")
        if not cards:
            text = soup.get_text(" ", strip=True).lower()
            if not text or any(term in text for term in ("no results", "no matching jobs")):
                break
            raise SourceError("LinkedIn returned an unexpected page with no job cards.")

        before = len(jobs)
        parsed = 0
        for card in cards:
            job_id = _job_id_from_urn(card)
            title = card.select_one(".base-search-card__title")
            if not (job_id and title):
                continue
            parsed += 1
            if job_id in seen:
                continue
            seen.add(job_id)
            company = card.select_one(".base-search-card__subtitle")
            location_element = card.select_one(".job-search-card__location")
            posted = card.select_one("time")
            jobs.append({
                "id": f"linkedin:{job_id}",
                "board": "linkedin",
                "title": title.get_text(" ", strip=True),
                "company": company.get_text(" ", strip=True) if company else "",
                "location": _remote_label(location_element.get_text(" ", strip=True) if location_element else "", remote_only),
                "url": f"https://www.linkedin.com/jobs/view/{job_id}/",
                "posted": (posted.get("datetime") or posted.get_text(strip=True)) if posted else "",
                "description": "",
            })
            if len(jobs) >= max_results:
                break
        if not parsed:
            raise SourceError("LinkedIn job cards could not be parsed; the page layout may have changed.")
        if len(jobs) == before or len(jobs) >= max_results:
            break
        if page_index + 1 < page_limit:
            time.sleep(random.uniform(2.0, 4.5))

    log.info("LinkedIn '%s' @ '%s': %d jobs", keywords, location, len(jobs))
    return jobs


def fetch_description(job: dict) -> str:
    """Fetch a description; failure is explicit so a run can report degraded scoring."""
    job_id = job["id"].split(":", 1)[1]
    response = _get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}")
    soup = BeautifulSoup(response.text, "html.parser")
    _check_page(soup)
    description = soup.select_one(".show-more-less-html__markup")
    if not description:
        raise SourceError(f"LinkedIn description unavailable for {job['id']}.")
    return description.get_text("\n", strip=True)

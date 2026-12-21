"""HTTP fetching for yuc.wiki pages."""

from __future__ import annotations

import re
import time

import requests

DEFAULT_BASE_URL = "https://yuc.wiki"
USER_AGENT = "yuc-wiki-data/0.1 (+https://github.com/ACGMN-I-Project/yuc-wiki-data)"
SEASON_LINK_RE = re.compile(r'href="(?:https?://yuc\.wiki)?/(\d{6})/?"')


class FetchError(RuntimeError):
    """Raised when a page cannot be fetched after all retries."""


def discover_season_slugs(archives_html: str) -> list[str]:
    """Return the season page slugs (``YYYYMM``) linked from /archives/."""
    return sorted(set(SEASON_LINK_RE.findall(archives_html)))


class Fetcher:
    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        timeout: float = 30.0,
        retries: int = 5,
        delay: float = 0.5,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = max(1, retries)
        self.delay = max(0.0, delay)
        self.session = session or requests.Session()
        # The source host sporadically resets keep-alive connections, so use
        # a fresh connection per request (it is a static GitHub Pages site).
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Connection": "close",
            }
        )

    def url_for(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def get_text(self, path: str) -> str:
        url = self.url_for(path)
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = self.session.get(url, timeout=self.timeout)
                resp.raise_for_status()
                text = resp.text
                if self.delay:
                    time.sleep(self.delay)
                return text
            except requests.RequestException as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(min(2 ** (attempt - 1), 8))
        raise FetchError(f"GET {url} failed after {self.retries} attempts: {last_error}")


def fetch_all(fetcher: Fetcher) -> dict[str, str]:
    """Fetch every page needed to rebuild the data set.

    Returned keys: ``archives``, ``new``, ``sp``, ``movie``,
    ``season:<YYYYMM>`` for every season page, and ``atom`` (empty string
    if the feed cannot be fetched).
    """
    pages: dict[str, str] = {}
    pages["archives"] = fetcher.get_text("/archives/")
    slugs = discover_season_slugs(pages["archives"])
    if not slugs:
        raise FetchError("no season links found on /archives/")
    pages["new"] = fetcher.get_text("/new/")
    pages["sp"] = fetcher.get_text("/sp/")
    pages["movie"] = fetcher.get_text("/movie/")
    for slug in slugs:
        pages[f"season:{slug}"] = fetcher.get_text(f"/{slug}/")
    try:
        pages["atom"] = fetcher.get_text("/atom.xml")
    except FetchError:
        pages["atom"] = ""
    return pages

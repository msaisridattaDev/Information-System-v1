"""Full-text extraction with a fallback chain, cheapest first:

1. GPT Researcher's Scraper: plain HTTP + BeautifulSoup, PDF and (patched) arXiv
   full text, block-page/word-list/raw-PDF rejection, SSRF guard.
2. crawl4ai headless browser for what (1) could not get: JS pages, simple bot walls.
   Robots-aware. Output gets the same quality checks (S4: Nature returned a
   211-char page with success=True).
3. Wayback Machine via cdx_toolkit (S3b: reliable, ~15 s per page).
4. Common Crawl index, last: it failed 4 of 5 times in testing (S3), so short
   timeouts and a circuit breaker that switches it off after 3 failures.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass

import requests

from .config import Settings

log = logging.getLogger("harvester")


@dataclass
class Fetched:
    url: str
    text: str
    title: str
    method: str
    archived_at: str = ""


def good(text: str | None, min_chars: int) -> bool:
    from gpt_researcher.scraper.scraper import _looks_like_block_page

    return bool(text) and len(text) >= min_chars and not _looks_like_block_page(text)


async def fetch_all(urls: list[str], cfg: Settings) -> tuple[dict[str, Fetched], list[str]]:
    """Returns ({url: Fetched}, [urls that every stage failed on])."""
    urls = list(dict.fromkeys(u for u in urls if u))
    got: dict[str, Fetched] = {}
    if not urls:
        return got, []

    # 1. HTTP scraper
    from gpt_researcher.scraper import Scraper
    from gpt_researcher.utils.workers import WorkerPool

    try:
        rows = await Scraper(urls, cfg.user_agent, "bs", WorkerPool(cfg.scraper_workers)).run()
        for r in rows:
            if good(r.get("raw_content"), cfg.min_chars):
                got[r["url"]] = Fetched(r["url"], r["raw_content"], r.get("title") or "", "http")
    except Exception as exc:
        log.warning("scraper stage failed: %s", exc)

    # 2. browser (skip PDF endpoints: Chromium starts a download and hangs instead of rendering)
    todo = [u for u in urls if u not in got and not _PDF_LIKE.search(u)]
    if cfg.browser and todo:
        try:
            got.update(await _browser(todo, cfg))
        except Exception as exc:
            log.warning("browser stage failed: %s: %s", type(exc).__name__, exc)

    # 3 + 4. archives
    todo = [u for u in urls if u not in got][:cfg.archive_per_round]
    if cfg.archive and todo:
        # cdx_toolkit paces the Wayback host at ~6 s per request, so cap count and wall time.
        sem = asyncio.Semaphore(3)
        deadline = asyncio.get_running_loop().time() + cfg.archive_seconds

        async def arch(u: str):
            async with sem:
                if asyncio.get_running_loop().time() > deadline:
                    return u, None
                return u, await asyncio.to_thread(fetch_archived, u, cfg.min_chars)

        for u, f in await asyncio.gather(*(arch(u) for u in todo)):
            if f:
                got[u] = f
    return got, [u for u in urls if u not in got]


_PDF_LIKE = re.compile(r"(\.pdf$|/pdf(/|$)|/download(/|$)|/bitstream/|/track/pdf/|[?&](download|format)=pdf)", re.I)


async def _browser(urls: list[str], cfg: Settings) -> dict[str, Fetched]:
    """One shared headless browser; each URL gets its own timeout so a stuck page
    cannot sink the batch (arun_many over a whole batch hung once in testing)."""
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig

    out: dict[str, Fetched] = {}
    run_cfg = CrawlerRunConfig(cache_mode=CacheMode.BYPASS, check_robots_txt=True, page_timeout=30_000, verbose=False)
    sem = asyncio.Semaphore(cfg.browser_sessions)
    async with AsyncWebCrawler(config=BrowserConfig(headless=True, verbose=False, user_agent=cfg.user_agent)) as c:
        async def one(url: str) -> None:
            async with sem:
                try:
                    r = await asyncio.wait_for(c.arun(url, config=run_cfg), timeout=60)
                except Exception:
                    return
                text = (r.markdown.raw_markdown if r.success and r.markdown else "") or ""
                if good(text, cfg.min_chars):
                    out[url] = Fetched(url, text, (r.metadata or {}).get("title") or "", "browser")

        await asyncio.gather(*(one(u) for u in urls))
    return out


# --------------------------------------------------------------------------- archives
def _to_text(payload: bytes, url: str) -> tuple[str, str]:
    """HTML (or PDF) bytes from an archive -> (text, title), using GPT Researcher's cleaners."""
    if payload[:5] == b"%PDF-":
        import pymupdf  # a gpt-researcher dependency
        with pymupdf.open(stream=payload, filetype="pdf") as doc:
            return "\n".join(page.get_text() for page in doc), ""
    from bs4 import BeautifulSoup
    from gpt_researcher.scraper.utils import clean_soup, extract_title, get_text_from_soup

    soup = BeautifulSoup(payload, "lxml")
    title = extract_title(soup)
    return get_text_from_soup(clean_soup(soup)), title


def _wayback(url: str) -> tuple[bytes, str] | None:
    import cdx_toolkit

    cdx = cdx_toolkit.CDXFetcher(source="ia")
    for cap in cdx.iter(url, limit=3, filter=["status:200"]):
        try:
            return cap.content, cap["timestamp"]
        except Exception:
            continue
    return None


class _CommonCrawl:
    failures = 0
    disabled = False
    indexes: list[str] = []

    @classmethod
    def fetch(cls, url: str) -> tuple[bytes, str] | None:
        if cls.disabled:
            return None
        import cdx_toolkit

        try:
            if not cls.indexes:
                r = requests.get("https://index.commoncrawl.org/collinfo.json", timeout=15)
                cls.indexes = [c["id"] for c in r.json()[:3]]
            for idx in cls.indexes:
                r = requests.get(f"https://index.commoncrawl.org/{idx}-index", timeout=20, params={
                    "url": url, "output": "json", "limit": 1, "filter": "status:200"})
                if r.status_code == 404:
                    continue
                r.raise_for_status()
                rec = json.loads(r.text.splitlines()[0])
                cap = cdx_toolkit.CaptureObject(rec, warc_download_prefix="https://data.commoncrawl.org")
                cls.failures = 0
                return cap.content, rec.get("timestamp", "")
            cls.failures = 0
            return None
        except Exception as exc:
            cls.failures += 1
            if cls.failures >= 3 and not cls.disabled:
                cls.disabled = True
                log.warning("Common Crawl index unavailable (%s); disabled for this run", type(exc).__name__)
            return None


def fetch_archived(url: str, min_chars: int) -> Fetched | None:
    for method, fn in (("wayback", _wayback), ("commoncrawl", _CommonCrawl.fetch)):
        try:
            hit = fn(url)
            if not hit:
                continue
            text, title = _to_text(hit[0], url)
            if good(text, min_chars):
                return Fetched(url, text, title, method, hit[1])
        except Exception as exc:
            log.debug("%s failed for %s: %s", method, url, exc)
    return None

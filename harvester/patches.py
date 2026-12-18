"""Runtime fixes for the reused libraries (no forks).

1. GPT Researcher routes every arxiv.org link to ArxivScraper, which returns
   only the abstract (~1.2k chars). Smoke test S1b/S2: the PDF scraper gets the
   full paper (60-165k chars). We route /abs/ and /pdf/ links to the PDF
   scraper and rewrite /abs/ to /pdf/.
2. gpt-researcher and crawl4ai both install a `litellm` module (litellm and
   unclecode-litellm share 1,723 file paths; S0). Neither is imported on our
   path unless GPT Researcher is configured with a `litellm:` provider, so we
   refuse that configuration.
3. Quiet the very chatty library loggers.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import urlparse

_ARXIV_ID = re.compile(r"/(?:abs|pdf)/([^?#]+?)(?:\.pdf)?$")
_applied = False


def arxiv_pdf_url(link: str) -> str:
    m = _ARXIV_ID.search(urlparse(link).path)
    return f"https://arxiv.org/pdf/{m.group(1)}" if m else link


def apply(gptr_config: Path) -> None:
    global _applied
    if _applied:
        return
    import os
    import warnings

    os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")  # crawl4ai prints an upsell banner on blocked pages
    warnings.filterwarnings("ignore", category=FutureWarning, module="fitz")
    from gpt_researcher.scraper import PyMuPDFScraper, Scraper

    class ArxivPdfScraper(PyMuPDFScraper):
        def __init__(self, link, session=None):
            super().__init__(arxiv_pdf_url(link), session)

    original = Scraper.get_scraper

    def get_scraper(self, link):
        parsed = urlparse(link)
        host = (parsed.hostname or "").removesuffix(".")
        if (host == "arxiv.org" or host.endswith(".arxiv.org")) and parsed.path.startswith(("/abs/", "/pdf/")):
            return ArxivPdfScraper
        return original(self, link)

    Scraper.get_scraper = get_scraper

    cfg = json.loads(gptr_config.read_text(encoding="utf-8"))
    for key in ("FAST_LLM", "SMART_LLM", "STRATEGIC_LLM"):
        if str(cfg.get(key, "")).startswith("litellm:"):
            raise SystemExit(f"{key}={cfg[key]}: the litellm provider is disabled in this environment "
                             "(gpt-researcher and crawl4ai ship conflicting litellm copies). Use e.g. openai:<model>.")

    for name in ("gpt_researcher", "research", "httpx", "httpcore", "langchain", "openai", "urllib3",
                 "primp", "duckduckgo_search", "ddgs", "cdx_toolkit", "paperseek_core", "pypdf", "fitz"):
        logging.getLogger(name).setLevel(logging.WARNING)
    _applied = True

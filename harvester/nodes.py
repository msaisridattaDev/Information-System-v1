"""Retrieval for one query: the web lane (GPT Researcher) and the paper lane
(PaperSeek source adapters), plus citation expansion and open-access lookup.
Thin wrappers only; all retrieval logic is the reused libraries'."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .store import tokens

log = logging.getLogger("harvester")


# --------------------------------------------------------------------------- web lane
@dataclass
class WebResult:
    sources: list[dict] = field(default_factory=list)   # {url, raw_content, title}
    failed: dict[str, str] = field(default_factory=dict)  # url -> reason
    cost: float = 0.0
    error: str = ""


async def web_node(query: str, cfg: Settings, shared_visited: set[str]) -> WebResult:
    """GPT Researcher's normal research step: LLM sub-query planning, every
    configured retriever, concurrent scraping. We keep the raw pages and the
    URLs that failed (for the full-text fallback chain); we never write a report."""
    from gpt_researcher import GPTResearcher

    out = WebResult()

    def observer(event: str, **fields: Any) -> None:
        if event == "fetch_failed" and fields.get("url"):
            out.failed[fields["url"]] = str(fields.get("reason_code") or "")

    researcher = GPTResearcher(
        query=query, report_type="research_report", config_path=str(cfg.gptr_config),
        visited_urls=shared_visited, verbose=False, headers={"retrievers": cfg.web_retrievers},
        agent="Research Agent", role="You are a meticulous research librarian collecting evidence.",
        research_observer=observer,
    )
    try:
        await researcher.conduct_research()
    except Exception as exc:  # one bad query must not stop the round
        out.error = f"{type(exc).__name__}: {exc}"[:300]
    out.sources = [s for s in researcher.get_research_sources() if s.get("raw_content")]
    got = {s.get("url") for s in out.sources}
    out.failed = {u: r for u, r in out.failed.items() if u not in got}
    out.cost = researcher.get_costs()
    return out


async def web_node_lite(query: str, cfg: Settings) -> WebResult:
    """Web lane without an LLM: GPT Researcher's retrievers + its HTTP scraper.
    Used when the LLM is unavailable; no sub-query planning."""
    from dataclasses import replace

    from gpt_researcher.actions.retriever import get_retriever

    from .fulltext import fetch_all

    out = WebResult()
    urls: list[str] = []
    for name in cfg.web_retrievers.split(","):
        cls = get_retriever(name.strip())
        if cls is None:
            continue
        try:
            hits = await asyncio.to_thread(lambda: cls(query).search(max_results=10)) or []
            urls += [h.get("href") or h.get("url") for h in hits if isinstance(h, dict)]
        except Exception as exc:
            out.error = f"{name}: {type(exc).__name__}: {exc}"[:200]
    got, failed = await fetch_all([u for u in urls if u], replace(cfg, browser=False, archive=False))
    out.sources = [{"url": f.url, "raw_content": f.text, "title": f.title} for f in got.values()]
    out.failed = {u: "fetch_failed" for u in failed}
    return out


# --------------------------------------------------------------------------- paper lane
class PaperLane:
    """PaperSeek's source adapters, used directly (no PaperSeek LLM workflow).
    They bring per-source pacing, 429 handling and a normalized PaperRecord."""

    def __init__(self, cfg: Settings):
        from paperseek_core.sources.http import AsyncHttpTransport

        self.cfg = cfg
        self.transport = AsyncHttpTransport()
        self.sources = {name: self._build(name) for name in cfg.paper_sources}
        self.sources = {k: v for k, v in self.sources.items() if v is not None}
        self.openalex = self.sources.get("openalex") or self._build("openalex")
        self.unpaywall = bool(cfg.unpaywall_email)
        self._upw_sem = asyncio.Semaphore(5)

    def _build(self, name: str):
        c, t = self.cfg, self.transport
        from paperseek_core.sources import arxiv, crossref, openalex, pubmed, semantic_scholar
        factories = {
            "openalex": lambda: openalex.OpenAlexSource(transport=t, api_key=c.openalex_key, email=c.contact_email),
            "crossref": lambda: crossref.CrossrefSource(transport=t, email=c.contact_email),
            "arxiv": lambda: arxiv.ArxivSource(transport=t),
            "pubmed": lambda: pubmed.PubMedSource(transport=t, api_key=c.ncbi_key, email=c.contact_email,
                                                  tool="knowledge-harvester"),
            "semanticscholar": lambda: semantic_scholar.SemanticScholarSource(transport=t, api_key=c.s2_key),
        }
        if name not in factories:
            log.warning("unknown paper source %r ignored", name)
            return None
        return factories[name]()

    @staticmethod
    def arxiv_query(query: str) -> str:
        """arXiv needs field syntax; plain text returns 0 hits (smoke test S5)."""
        terms = tokens(query)[:3]
        return " AND ".join(f"all:{t}" for t in terms) or query

    async def search(self, query: str) -> tuple[list[dict], list[str]]:
        from paperseek_core.sources.contracts import SourceSearchRequest

        async def one(name, src):
            q = self.arxiv_query(query) if name == "arxiv" else query
            try:
                res = await asyncio.wait_for(
                    src.search(SourceSearchRequest(query=q, limit=self.cfg.papers_per_source)), timeout=120)
                return [paper_row(h, name) for h in res.hits], ""
            except Exception as exc:
                return [], f"{name}: {type(exc).__name__}: {str(exc)[:120]}"

        results = await asyncio.gather(*(one(n, s) for n, s in self.sources.items()))
        return [p for rows, _ in results for p in rows], [e for _, e in results if e]

    async def expand_citations(self, seed_raws: list[dict]) -> list[dict]:
        """PaperSeek CitationPipeline (OpenAlex references + citing works), no LLM."""
        from paperseek_core.citation import CitationPipeline
        from paperseek_core.models import CitationExpansionRequest, PaperRecord

        seeds = [PaperRecord.model_validate(r) for r in seed_raws]
        if not seeds:
            return []

        class _Quiet:
            on_checkpoint = None

            def on_event(self, event):
                pass

        result = await asyncio.wait_for(CitationPipeline(self.openalex, _Quiet()).run(CitationExpansionRequest(
            candidates=seeds, seed_candidates=seeds, seed_count=len(seeds), per_seed=self.cfg.citation_per_seed,
            max_records=self.cfg.citation_max, depth=self.cfg.citation_depth)), timeout=600)
        seen = {s.uid for s in seeds}
        return [paper_row(c, "openalex") for c in result.candidates if c.uid not in seen]

    async def open_access_pdf(self, doi: str) -> str:
        """Unpaywall v2 (one GET per DOI; the installed PaperSeek release has no Unpaywall client)."""
        if not (self.unpaywall and doi):
            return ""
        import httpx

        try:
            async with self._upw_sem, httpx.AsyncClient(timeout=20, headers={"User-Agent": self.cfg.user_agent}) as c:
                r = await c.get(f"https://api.unpaywall.org/v2/{doi}", params={"email": self.cfg.unpaywall_email})
            if r.status_code != 200:
                return ""
            work = r.json()
            for loc in [work.get("best_oa_location") or {}] + (work.get("oa_locations") or []):
                if loc.get("url_for_pdf"):
                    return loc["url_for_pdf"]
            return ""
        except Exception:
            return ""


def paper_row(rec, provider: str) -> dict:
    """PaperSeek PaperRecord -> the flat dict the store keeps."""
    ids, links = rec.identifiers, rec.links
    arxiv_id = (ids.arxiv if ids else "") or ""
    pdf = (links.pdf if links else "") or (f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else "")
    return {
        "provider": rec.provider or provider,
        "title": rec.title or "",
        "abstract": rec.abstract or "",
        "year": rec.source.publish_year if rec.source else None,
        "venue": rec.source.source_title if rec.source else "",
        "authors": [a.display_name for a in (rec.names.authors if rec.names else [])][:30],
        "doi": (ids.doi if ids else "") or "",
        "arxiv": arxiv_id,
        "openalex": (ids.openalex if ids else "") or (rec.uid if str(rec.uid).startswith("W") else ""),
        "pdf_url": pdf,
        "landing_url": (links.landing_page or links.record if links else "") or "",
        "cited_by": max([c.count for c in rec.citations], default=None),
        "raw": rec.model_dump(mode="json", exclude={"raw"}),
    }

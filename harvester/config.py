"""Run settings. Defaults aim at one topic in ~30-60 min for a few dollars;
every field can be overridden from the CLI (see __main__.py)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "topic"


def _env_list(name: str, default: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in os.getenv(name, default).split(",") if x.strip())


def find_codex() -> str | None:
    """CODEX_CLI, then `codex` on PATH, then the binary bundled with the VS Code ChatGPT extension."""
    import glob
    import shutil

    if os.getenv("CODEX_CLI"):
        return os.getenv("CODEX_CLI")
    if shutil.which("codex"):
        return shutil.which("codex")
    # the extension ships builds for every OS side by side: pick this OS's one
    pattern = "windows-*/codex.exe" if os.name == "nt" else ("macos-*/codex" if os.uname().sysname == "Darwin"
                                                            else "linux-*/codex")
    hits = glob.glob(os.path.expanduser(f"~/.vscode/extensions/openai.chatgpt-*/bin/{pattern}"))
    return max(hits, key=os.path.getmtime) if hits else None


@dataclass
class Settings:
    topic: str
    out_dir: Path

    # continuous loop
    rounds: int = 5                    # rounds to run in THIS invocation (rerun to continue)
    queries_per_round: int = 6
    seed_queries: int = 8
    user_queries: tuple[str, ...] = ()  # your own questions, queued first (--query, repeatable)
    budget_usd: float = 5.0            # stop when LLM spend (as estimated by GPT Researcher) reaches this
    novelty_threshold: float = 0.05    # stop after 2 rounds where < 5% of retrieved items were new
    max_gap_queries: int = 8           # new queries the gap step may add per round

    # LLM for seed queries, gap detection and learnings:
    #   codex = `codex exec` with your ChatGPT sign-in (no API key; same approach as deep-research)
    #   gptr  = GPT Researcher's own LLM settings in config/gptr.json (needs OPENAI_API_KEY)
    #   none  = no LLM: lexical gap detection only
    llm: str = field(default_factory=lambda: os.getenv("HARVEST_LLM", "codex" if find_codex() else "gptr"))
    codex_cli: str = field(default_factory=lambda: find_codex() or "codex")
    codex_model: str = field(default_factory=lambda: os.getenv("CODEX_MODEL", "gpt-5.6-sol"))
    codex_effort: str = field(default_factory=lambda: os.getenv("CODEX_EFFORT", "medium"))
    codex_timeout: int = 600           # seconds per codex call

    # web lane (GPT Researcher)
    web: bool = True
    web_concurrency: int = 3           # GPTResearcher instances in parallel
    gptr_config: Path = ROOT / "config" / "gptr.json"
    web_retrievers: str = field(default_factory=lambda: os.getenv(
        "HARVEST_WEB_RETRIEVERS", "tavily" if os.getenv("TAVILY_API_KEY") else "duckduckgo"))

    # paper lane (PaperSeek adapters)
    papers: bool = True
    paper_sources: tuple[str, ...] = field(default_factory=lambda: _env_list(
        "HARVEST_PAPER_SOURCES",
        "openalex,crossref,arxiv,pubmed" + (",semanticscholar" if os.getenv("SEMANTIC_SCHOLAR_API_KEY") else "")))
    papers_per_source: int = 50

    # citation expansion (PaperSeek CitationPipeline over OpenAlex)
    citations: bool = True
    citation_seeds: int = 8
    citation_per_seed: int = 10
    citation_depth: int = 1
    citation_max: int = 150

    # full text (GPT Researcher scraper -> crawl4ai -> Wayback -> Common Crawl)
    fulltext: bool = True
    fulltext_papers_per_round: int = 40
    fulltext_urls_per_round: int = 60
    scraper_workers: int = 20
    browser: bool = True
    browser_sessions: int = 6
    archive: bool = True
    archive_per_round: int = 20
    archive_seconds: int = 300
    min_chars: int = 500

    # identities / keys (all optional)
    contact_email: str = field(default_factory=lambda: os.getenv("CONTACT_EMAIL", ""))
    openalex_key: str = field(default_factory=lambda: os.getenv("OPENALEX_API_KEY", ""))
    ncbi_key: str = field(default_factory=lambda: os.getenv("NCBI_API_KEY", ""))
    s2_key: str = field(default_factory=lambda: os.getenv("SEMANTIC_SCHOLAR_API_KEY", ""))
    unpaywall_email: str = field(default_factory=lambda: os.getenv("UNPAYWALL_EMAIL", ""))
    user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) " \
                      "Chrome/131.0 Safari/537.36 knowledge-harvester"

    @property
    def db_path(self) -> Path:
        return self.out_dir / "harvest.db"

# Topic-Driven Knowledge Harvester: Technical Investigation

Status: investigation only. Nothing is built yet.
Date: 2026-12-14

> **Superseded in part by [integration-recommendation.md](integration-recommendation.md)** (smoke-tested). The architecture in §4–5 is replaced: one venv, PaperSeek used as a library, and our own continuous loop instead of GPT Researcher's deep mode. Open questions 1–2 are resolved. See §6 of that document.
Code inspected (shallow clones of default branches):

| Repo | Commit | Python files |
|---|---|---|
| assafelovic/gpt-researcher | `38bfe68` (2026-11-28), v0.17.0 | 443 |
| unclecode/crawl4ai | `4e4bab5` (2026-11-23) | 543 |
| paperseek/paperseek | `de11b26` (2026-11-16), v1.0.0b6 | 242 |
| commoncrawl/* (org, ~90 repos) | `cdx_toolkit`, `cc-index-table`, `cc-index-server`, `cc-vec`, `cc-pyspark`, `cc-downloader`, `whirlwind-python` | n/a |

---

## 1. Summary

1. **No single repo is a harvester.** GPT Researcher and PaperSeek both search for a reading set and then shrink it (GPT Researcher compresses context, PaperSeek ranks with an LLM). Both keep the raw material internally. We get the volume by reading what they collect and ignoring their final output.
2. **GPT Researcher can coordinate the work, but it shouldn't wrap PaperSeek.** Its recursive deep-research loop, query expansion, multi-retriever fan-out, scraping and URL dedup are exactly what we need. PaperSeek doesn't fit inside it: PaperSeek runs one source per run, needs its own LLM, writes to its own SQLite database, and pins its dependencies exactly. Run PaperSeek beside GPT Researcher as a separate step instead.
3. **Common Crawl has no keyword or topic search.** Every CC interface (CDX API, columnar index, cc-vec) looks things up by URL, domain, language or MIME type. Topic-driven use only works in two ways: (a) fetching archived copies of URLs that other parts of the system already found, and (b) listing all URLs on relevant domains. crawl4ai already does (b).
4. **Most of the integration code already exists:**
   - GPT Researcher already includes OpenAlex, arXiv, Semantic Scholar and PubMed Central retrievers. PubMed Central returns full text.
   - crawl4ai's `AsyncUrlSeeder` already queries the Common Crawl CDX index plus sitemaps and ranks URLs with BM25.
   - `cdx_toolkit` already fetches archived page content from both Common Crawl and the Wayback Machine.
   - PaperSeek's CLI already returns JSON.
5. **Minimum custom code is about 550 lines of Python across 7 files, with no forks.** Everything is called as a library or a subprocess, and nothing in the upstream repos is patched.
6. **Effort: about 6–8 developer-days to a working MVP**, which is roughly one week for two people.
7. **Blockers:**
   - GPT Researcher and PaperSeek both require **Python ≥ 3.12**. This machine has 3.10.8.
   - crawl4ai and GPT Researcher both install a Python module named `litellm`, so they conflict in one environment (details in §6).
   - The Common Crawl index server is strictly rate-limited.
   - Paywalls set a hard ceiling on full-text coverage.

---

## 2. What each repo actually provides (from source)

### 2.1 GPT Researcher (`gpt_researcher/`)

**How a run flows:**

```
GPTResearcher(query, report_type="deep").conduct_research()
  -> DeepResearchSkill.run()                          skills/deep_research.py:598
       generate_research_plan()   (LLM: follow-up questions)
       deep_research(query, breadth, depth)           :396
         generate_search_queries() (LLM: `breadth` SERP queries)
         for each query (Semaphore(DEEP_RESEARCH_CONCURRENCY)):
             child = GPTResearcher(query, visited_urls=shared)   :450
             child.conduct_research()
               -> ResearchConductor: plan sub-queries (LLM)
               -> per sub-query: every retriever .search(max_results)
               -> Scraper(urls).run()  (bs/pdf/arxiv, WorkerPool)
               -> research_sources.extend(raw pages)   skills/browser.py:61
               -> select_context(): compresses raw pages to context for the LLM
             process_research_results() (LLM: learnings + follow-up questions)
         recurse for each result: breadth//2, depth-1   :552
  -> research_sources = all raw sources                :658
```

**Reusable as-is:**
- **Query expansion:** sub-query planning plus recursive follow-up questions. This covers the "recursive searches" requirement.
- **Retrievers** (`retrievers/`): Tavily, Serper, SerpAPI, Google, Bing, Brave, Exa, DuckDuckGo, SearX, **OpenAlex, arXiv, Semantic Scholar, PubMed Central** and others.
  - Several can run at once: `RETRIEVER=tavily,openalex,arxiv,...`, resolved in `actions/retriever.py:151`.
  - PubMed Central declares `requires_scraping=False` and returns full article text.
  - OpenAlex and Semantic Scholar return the open-access PDF URL when there is one.
- **Scraping** (`scraper/scraper.py`):
  - Routes by URL type: `.pdf` → pypdf, `arxiv.org` → arXiv scraper, everything else → the scraper set in `SCRAPER`.
  - Rejects anti-bot pages, word-list dumps and raw PDF bytes, and retries the PDF case with the PDF scraper.
  - Blocks SSRF (requests to internal or local addresses).
  - Runs concurrently through `WorkerPool(MAX_SCRAPER_WORKERS)` with an optional global rate limit.
- **Raw output:**
  - `get_research_sources()` returns `[{url, raw_content, title, image_urls}]` for every page that scraped successfully, before any compression.
  - `visited_urls` holds every URL attempted. So **failed URLs = `visited_urls` minus the URLs in `research_sources`**, and we can send them to fallback fetchers without patching GPT Researcher.
- **Cost reporting:** `get_costs()` returns the LLM spend for the run.

**Extension points:**
- **Retriever plugins with no fork:** the `gpt_researcher.retrievers` entry-point group (`actions/retriever.py:138`, `_load_plugin_retriever`). Any installed package can register a new retriever name.
- **Custom retriever over HTTP:** `RETRIEVER=custom` with `RETRIEVER_ENDPOINT` returning `[{url, raw_content}]`.
- **MCP retriever:** an LLM picks 2–3 MCP tools for each query and then runs them through the LLM. It costs money on every query, gives no control over volume, and is a poor fit for PaperSeek's start-then-poll MCP tools. **Not recommended.**
- **Scrapers are a hard-coded dict** (`Scraper.get_scraper`, `SCRAPER_CLASSES`). Adding crawl4ai inside GPT Researcher means editing two lines in a fork or replacing that method at runtime. The MVP doesn't need this: we run crawl4ai as a fallback outside GPT Researcher.

**Limits that matter for volume:**
- **Low defaults:** `MAX_SEARCH_RESULTS_PER_QUERY=5`, `DEEP_RESEARCH_BREADTH=3`, `DEPTH=2`, `CONCURRENCY=4`. All are configurable through a config JSON or environment variables.
- **Deeper levels run one branch at a time.** `deep_research` awaits each result's recursion inside a `for` loop (`skills/deep_research.py:541-565`). Only the queries within one level run concurrently. **Fix without forking:** run several deep researchers at once from our own code, one per topic facet.
- **Compression is wasteful for our purpose.**
  - The default `CONTEXT_FILTER=auto` resolves to the keyword filter unless a Typesafe key is present. That only affects what feeds the learnings LLM call; the raw content is still kept.
  - `none` would pass all raw text into the LLM prompts and blow up token cost.
  - `embeddings` would spend money for no benefit to us.
  - **Recommendation:** set `CONTEXT_FILTER=keyword` explicitly. It is free, lexical, and keeps prompts small.
- **No pacing per scholarly API.** Semantic Scholar (about 1 request/second) and arXiv (3 seconds between requests) will return 429 errors under high concurrency. Those failures only show up as missing results.
- **Requirements:** Python ≥ 3.12. Dependencies are LangChain v1 plus `litellm>=1.71`.

### 2.2 crawl4ai (`crawl4ai/`)

| Capability | Where | Use for us |
|---|---|---|
| `AsyncWebCrawler.arun_many(urls, config, dispatcher)` | `async_webcrawler.py:1009` | Bulk headless-browser fetch that outputs Markdown. Used as the fallback for JS-heavy or blocked pages. |
| `MemoryAdaptiveDispatcher(memory_threshold_percent=90, max_session_permit=20, rate_limiter=RateLimiter(...))` | `async_dispatcher.py:148` | Concurrency limited by available memory, with backoff per domain on 429/503. |
| `AsyncUrlSeeder.urls()/many_urls(domains, SeedingConfig(source="sitemap+cc", query=topic, extract_head=True, scoring_method="bm25", score_threshold=...))` | `async_url_seeder.py:388/581`, `async_configs.py:2698` | **Explores whole websites.** Lists every URL on a domain from sitemaps plus the Common Crawl CDX index, reads each page's `<head>`, scores it with BM25 against the topic and filters out junk URLs. Up to `concurrency=1000`, throttled by `hits_per_sec`. |
| `BestFirstCrawlingStrategy(max_depth, url_scorer=KeywordRelevanceScorer(keywords), filter_chain, max_pages)` | `deep_crawling/bff_strategy.py:28` | Follows links from a seed URL in order of relevance. |
| `AdaptiveCrawler(AdaptiveConfig(strategy="statistical", confidence_threshold, max_pages))` | `adaptive_crawler.py:1293` | Crawls until it judges the topic is covered. Optional; the URL seeder plus `arun_many` is simpler. |
| `PDFCrawlerStrategy` (`processors/pdf`, extra `crawl4ai[pdf]`) | | We don't need it; GPT Researcher's PDF scraper covers this. |
| Docker server with REST endpoints and MCP tools (`md`, `html`, `screenshot`, `pdf`) | `deploy/docker/server.py` | Optional alternative if the `litellm` conflict hurts (§6). Note that its `pdf` tool *renders* a page to PDF; it does not extract text from PDFs. |

**Common Crawl integration that already exists** (`_from_cc`, `async_url_seeder.py:853`):
- It queries `index.commoncrawl.org/{latest}-index?url=*.domain/*&output=json`.
- It returns **URLs only**. It doesn't fetch archived content, uses only the latest crawl, and reads only the first CDX result page with no pagination, so very large domains are truncated.
- Results are cached locally as JSONL.
- Good enough for discovering URLs on a domain.

Requirements: Python ≥ 3.10, Playwright browsers installed with `crawl4ai-setup`, and the pinned `unclecode-litellm==1.81.13`.

### 2.3 PaperSeek (`backend/src/paperseek_core`, `paperseek_community`)

**How a run flows** (`workflow/research.py:65`, one `SourcePort` per run):

```
QueryLoopPipeline   LLM plans source-specific queries, then refines them over up to
                    12 iterations using feedback from hit counts
RetrievalPipeline   collects multiple search lanes (relevance, semantic, ...) and fuses them (RRF)
CitationPipeline    expands along OpenAlex references and citing works (depth ≤ 3)
CandidateSelection  embedding/rerank (optional)
RankingPipeline     LLM-scores candidates in batches of 64 with concurrency 8
FinalResultAssembler (+ ResultEnricher: Unpaywall OA PDF, venue metrics)
```

**Search budgets** (`budgets.py`):

| Budget | Query iterations | Retrieval pool | LLM-ranked | Citation seeds × per seed, max records, depth |
|---|---|---|---|---|
| `max` | 12 | 10,000 | 1,024 | 30 × 10, max 320, depth 3 |

**Sources** (`composition.py:203`): OpenAlex, arXiv, Crossref, Semantic Scholar, PubMed, Google Scholar (via Serper), PaperHub/OpenReview, Web of Science, Wanfang, NSSD and Yiigle.
- **New compared with GPT Researcher:** Crossref, OpenReview, Google Scholar, Web of Science, the Chinese databases, Unpaywall, and citation-graph expansion.
- **Rate limiting** (`sources/rate_limit.py`): pacing is shared across the whole process for each source and credential. arXiv waits 3.1 s between requests, Semantic Scholar 1.2 s, PubMed 0.11–0.34 s.
- **Errors** are typed, so 429s are recognized and retried.

**Ways to call it:**
- CLI `paperseek search "<q>" --source X --search-budget max --output json`. Its output is the ranked results only, as `PaperRecord` dicts with title, abstract, `links.pdf`, `identifiers.doi` and citations.
- HTTP API (`/api/v1`).
- MCP server (`paperseek-mcp`) with tools `start_search`, `get_search_status`, `get_search_results`, `get_citation_graph`, `export_results` and more.
- Directly as a Python library through `ResearchWorkflow`.

**Limits:**
- **One source per run.** For several sources we start several runs in parallel; `PAPERSEEK_MAX_CONCURRENT_RUNS=4` applies to its worker, but separate CLI processes are independent.
- **Abstracts only.** It never fetches full text; it provides PDF and open-access links.
- **CLI output stops at the ranked set** (at most 1,024 per run). The full retrieval pool of up to 10,000 is saved as a "bibliometric corpus" artifact on disk. Reading that file directly would multiply volume. *The file format still needs checking (day-1 spike).*
- **Unpaywall enrichment** runs only when an Unpaywall contact email is configured (`settings.unpaywall_email`). It is written as annotations. *Need to check whether the CLI JSON includes annotations.*
- **Requirements:** Python ≥ 3.12 and **exact pins** (`fastapi==0.141.1`, `httpx==0.28.1`, `pydantic==2.13.4`, `sqlalchemy==2.0.51`). **Give it its own virtual environment.**

### 2.4 Common Crawl (org)

| Tool | What it really does | Verdict |
|---|---|---|
| **`cdx_toolkit`** (`CDXFetcher(source='cc' or 'ia')`) | Queries CDX captures by URL or prefix with date ranges and filters; `capture.content/.text` fetches the WARC record with an HTTP byte-range request from `data.commoncrawl.org`. **Also works against the Wayback Machine** (`source='ia'`). Built-in polite pacing: index 1.0 s, data 0.55 s, IA 6.0 s (`settings.py`). Synchronous (`requests`). | **Reuse.** Use it as the archive fallback for URLs that are dead, blocked or changed. |
| `cc-index-table` | Columnar Parquet index (url, host, path, language, MIME, status, WARC offset) that can be queried with Athena, Spark or DuckDB. 30 example SQL files. | v2 only: bulk domain or language slices. Athena costs about $5/TB scanned. |
| `cc-vec` | Athena search, range-fetch from S3, then an OpenAI vector store; has a CLI, library and MCP server. | Not for the MVP. It needs AWS credentials and an S3 bucket, and filtering is still by URL pattern only. |
| `cc-pyspark`, `cc-downloader`, `whirlwind-python`, `warcio` | Bulk processing of WARC/WET files. | Overkill. Monthly crawls are about 100 TB. |
| **What is missing everywhere** | **No full-text or keyword search over Common Crawl.** | A topic can only reach CC through URLs or domains that other steps found. |

---

## 3. Answers to the specific questions

### Which existing functionality can be reused directly?

| Need | Reused component | Custom code |
|---|---|---|
| Query expansion and recursive follow-ups | GPT Researcher `DeepResearchSkill` | Config only |
| Web search fan-out | GPT Researcher retrievers (Tavily/Serper plus others) | Config only |
| Paper discovery, scholarly APIs | GPT Researcher OpenAlex/arXiv/Semantic Scholar/PMC retrievers, plus PaperSeek's 11 sources | Subprocess wrapper |
| Query refinement and citation expansion for papers | PaperSeek `QueryLoopPipeline` + `CitationPipeline` | None |
| HTML/PDF text extraction and junk filtering | GPT Researcher `Scraper` (callable standalone) | Call it |
| JS-heavy or bot-protected pages | crawl4ai `arun_many` + `MemoryAdaptiveDispatcher` | ~40 lines |
| Website exploration | crawl4ai `AsyncUrlSeeder` (sitemaps + CC + BM25) | ~50 lines |
| Archived content | `cdx_toolkit` (Common Crawl, then Wayback) | ~40 lines |
| Open-access PDF lookup | PaperSeek Unpaywall + OpenAlex `pdf_url` | None |
| Dedup and storage | none | ~60 lines |

### Can GPT Researcher coordinate the other three?

**Partly, and it shouldn't do all of it.**
- **Yes for crawl4ai and Common Crawl through retriever plugins:** a plugin can return `requires_scraping=False` content. But both are URL-driven, not query-driven, so they don't fit the retriever contract `search(query) → results`.
- **Technically yes for PaperSeek** through the entry-point plugin or MCP. But each GPT Researcher sub-query would start a full PaperSeek LLM workflow: about 12 LLM iterations plus ranking, taking minutes and costing money, nested inside every node of GPT Researcher's recursion. **That multiplies cost and time.**

**Recommendation:** a 150-line Python script coordinates everything. GPT Researcher handles web and scholarly-API recursion, PaperSeek handles the deep paper sweep, and crawl4ai plus `cdx_toolkit` handle full text and fallbacks.

### Which existing integrations eliminate development effort?

1. GPT Researcher's built-in scholarly retrievers, including PubMed Central full text. These make a custom PaperSeek retriever plugin unnecessary for the MVP.
2. crawl4ai's Common Crawl plus sitemap URL seeder with BM25 scoring. This makes custom CDX domain-listing code unnecessary.
3. `cdx_toolkit`'s combined Common Crawl and Wayback client with WARC range fetch and pacing. This makes custom WARC handling unnecessary.
4. PaperSeek's shared per-source rate limiting, Unpaywall enrichment and citation graph.
5. GPT Researcher's `visited_urls` / `research_sources` split. It tells us which URLs failed without any patch.

### How do we maximize volume, concurrency, coverage and relevance?

**Volume:**
- `MAX_SEARCH_RESULTS_PER_QUERY=20`, `DEEP_RESEARCH_BREADTH=6`, `DEPTH=3`.
- 5–6 retrievers at once.
- PaperSeek `--search-budget max` on 4–5 sources.
- Unpaywall plus OpenAlex `pdf_url` for full text.
- Seed domains with crawl4ai.

**Concurrency:**
- Get around the one-branch-at-a-time recursion by running **N facet-level deep researchers at once** with `asyncio.gather`.
- PaperSeek as parallel subprocesses, one per source.
- crawl4ai's dispatcher, limited by memory.
- `MAX_SCRAPER_WORKERS=30`.

**Coverage:**

| Layer | What it covers |
|---|---|
| Web search | Current web |
| Scholarly APIs | Paper metadata and open access |
| Citation graph | Papers that keyword search misses |
| Domain seeding (sitemaps + CC) | Deep site content that search engines don't surface |
| Common Crawl and Wayback | Dead or blocked pages |

**Relevance:**
- GPT Researcher's LLM query planning and PaperSeek's LLM ranking produce relevance scores we can keep as metadata. Keep everything; don't filter.
- crawl4ai's BM25 `score_threshold` controls domain expansion.
- Cheap final check: optional BM25 or embedding score per document, stored as a column. Use it for sorting, never for dropping documents.

**Expected yield for one topic at the settings above** (my estimate, not measured):

| Source | Documents |
|---|---|
| GPT Researcher | 104 researchers (8 + 32 + 64 at breadth 8 / depth 3; about 60 at breadth 6) × ~4 sub-queries × ~6 retrievers × up to 20 results → after dedup, about **3k–8k scraped pages** |
| PaperSeek | 5 sources × up to 1,024 ranked results (up to 10k each from the pool file) → about **2k–5k unique papers**, about 30–50% with an open-access full-text link |
| Domain seeding | Top 10 domains × up to 200 BM25-filtered URLs → about **1k–2k pages** |

### What is the minimum custom code?

About 550 lines in 7 files (§5). No forks.

### Technical blockers, API costs, scaling limits

See §6.

---

## 4. Proposed architecture (simplest working version)

```
                            harvester/run.py  "topic"
                                     |
        +----------------------------+-----------------------------+
        | asyncio.gather                                           |
        v                                                          v
 [A] WEB + SCHOLARLY LANE (same venv)             [B] PAPER LANE (separate py3.12 venv)
 1 LLM call -> 6-10 facets                        for src in openalex, arxiv, crossref,
 per facet (parallel):                                     semanticscholar, pubmed:
   GPTResearcher(facet, report_type="deep")          subprocess: paperseek search
     .conduct_research()                               --source src --search-budget max
   -> get_research_sources() (raw text)                --output json
   -> failed = visited_urls - sourced_urls         -> PaperRecords (abstract, doi, pdf link)
        |                                                          |
        +--------------------------+-------------------------------+
                                   v
                        [C] FULL-TEXT + FALLBACK (harvester/fulltext.py)
       paper pdf/landing links + GPT Researcher's failed URLs
          1. gpt_researcher.scraper.Scraper (bs / pdf / arxiv)   cheap HTTP
          2. crawl4ai arun_many + MemoryAdaptiveDispatcher       headless browser
          3. cdx_toolkit: Common Crawl capture, then Wayback      archive
                                   |
                        [D] DOMAIN EXPANSION (harvester/domains.py)
       top-K domains by hit count -> crawl4ai AsyncUrlSeeder
          (source="sitemap+cc", query=topic, bm25, score_threshold) -> arun_many
                                   v
                        harvester/store.py
       out/<topic-slug>/documents.jsonl   (one doc per line)
       out/<topic-slug>/papers.jsonl      (metadata, even without full text)
       out/<topic-slug>/seen.sqlite       (url / doi / content-hash dedup)
```

**Document record:**

```
{id, url, canonical_url, doi, title, text, text_len, source_lane, retriever,
 query, facet, depth, fetch_method (http|browser|cc|wayback), archived_at,
 relevance (optional), fetched_at}
```

---

## 5. Exact files, functions and changes

### 5.1 New code (all in our repo)

| File | Functions | Reuses | Lines |
|---|---|---|---|
| `harvester/run.py` | `main(topic, budget)`: expand facets (1 LLM call via `litellm.acompletion`, already installed), `asyncio.gather(web_lane…, paper_lane…)`, then `fulltext`, `domains`, `store`; prints stats and costs | | ~120 |
| `harvester/web_lane.py` | `async run_facet(facet, config_path) -> (sources, failed_urls, cost)`: builds `GPTResearcher(query=facet, report_type="deep", config_path=...)`, awaits `conduct_research()`, returns `get_research_sources()`, `visited_urls - sourced`, `get_costs()` | GPT Researcher | ~50 |
| `harvester/paper_lane.py` | `async run_source(topic, source) -> list[dict]`: `asyncio.create_subprocess_exec(PAPERSEEK_BIN, "search", topic, "--source", source, "--search-budget", budget, "--output", "json")`, parses JSON, maps `PaperRecord` to our paper row | PaperSeek CLI | ~70 |
| `harvester/fulltext.py` | `async fetch_all(urls) -> (docs, still_failed)`: stage 1 `Scraper(urls, ua, "bs", WorkerPool(30)).run()`; stage 2 `AsyncWebCrawler().arun_many(failed, CrawlerRunConfig(cache_mode=BYPASS), dispatcher=MemoryAdaptiveDispatcher(rate_limiter=RateLimiter()))` taking `result.markdown`; stage 3 `archive.fetch()` | GPT Researcher scraper, crawl4ai | ~120 |
| `harvester/archive.py` | `fetch(url) -> (text, ts, origin)`: `cdx_toolkit.CDXFetcher("cc").get(url, limit=1, filter=["status:200"])`, then `capture.text`; else `CDXFetcher("ia")`. Run with `asyncio.to_thread` under a semaphore (2–4) | cdx_toolkit | ~50 |
| `harvester/domains.py` | `async expand(topic, domains, k) -> urls`: `AsyncUrlSeeder().many_urls(domains, SeedingConfig(source="sitemap+cc", query=topic, extract_head=True, scoring_method="bm25", score_threshold=0.3, max_urls=200, hits_per_sec=5))` | crawl4ai | ~50 |
| `harvester/store.py` | `Store(dir)`: `add_doc`, `add_paper`, `seen(url/doi/hash)`, URL canonicalization, SQLite for the seen-sets, append-only JSONL | | ~70 |
| `config/gptr.json` | GPT Researcher overrides (below) | | — |
| `.env` | API keys | | — |

**`config/gptr.json`:**

```json
{
  "RETRIEVER": "tavily,openalex,arxiv,semantic_scholar,pubmed_central",
  "MAX_SEARCH_RESULTS_PER_QUERY": 20,
  "DEEP_RESEARCH_BREADTH": 6,
  "DEEP_RESEARCH_DEPTH": 3,
  "DEEP_RESEARCH_CONCURRENCY": 6,
  "CONTEXT_FILTER": "keyword",
  "MAX_SCRAPER_WORKERS": 30,
  "SCRAPER": "bs",
  "FAST_LLM": "openai:gpt-5.4-mini",
  "SMART_LLM": "openai:gpt-5.4-mini",
  "STRATEGIC_LLM": "openai:gpt-5.4-mini",
  "CURATE_SOURCES": false
}
```

- `SMART_LLM` is never used because we never call `write_report`.
- Use a cheap model for all three. Any litellm-supported provider works, including Claude.

### 5.2 Changes to upstream repos

**None for the MVP.** Optional later patches, only if measurements justify them:

| Patch | Where | Why | Size |
|---|---|---|---|
| P1 | GPT Researcher `skills/deep_research.py:541-565` | Run deeper branches with `asyncio.gather` instead of one after another. Speeds up a single deep run. | ~10 lines |
| P2 | GPT Researcher `scraper/scraper.py` `SCRAPER_CLASSES` + new `scraper/crawl4ai/` | crawl4ai as a first-class GPT Researcher scraper with `scrape_async()` returning `(content, images, title)` | ~50 lines (or replace `Scraper.get_scraper` at runtime, no fork) |
| P3 | Small package `gptr-paperseek` registering the `gpt_researcher.retrievers` entry point | GPT Researcher's recursion also hits Crossref, OpenReview and Google Scholar through PaperSeek's source adapters (`OpenAlexSource.search(SourceSearchRequest)`, *not* the full workflow) | ~60 lines (needs Python 3.12 venv sharing, see §6) |
| P4 | Read PaperSeek's bibliometric-corpus artifact from `FileArtifactStore` | Up to 10k papers per source instead of 1,024 | ~30 lines |

### 5.3 Dependencies and environments

```
venv-main   (Python 3.12):  gpt-researcher (pip, latest)   -> install FIRST
                            crawl4ai                       -> install SECOND, then `crawl4ai-setup` (Playwright Chromium)
                            cdx_toolkit
venv-papers (Python 3.12):  paperseek==1.0.0b6             (exact pins, isolated; called through its CLI path)
```

**API keys:**
- **LLM** (one provider is enough, used by both tools).
- **Tavily or Serper.**
- **OpenAlex** (free key, $1/day budget).
- **Semantic Scholar** (optional but needed for throughput).
- **NCBI** (optional).
- **Unpaywall contact email** (free).

---

## 6. Blockers, costs and scaling limits

### Blockers (must fix before day 1)

1. **Python 3.12+ is required** by GPT Researcher (`requires-python >=3.12`) and PaperSeek. This machine has 3.10.8. Install 3.12 and use `uv` or a venv.
2. **`litellm` module collision.**
   - crawl4ai pins `unclecode-litellm==1.81.13`. On PyPI this is described as a "pre-compromise fork of litellm", and it installs the same `litellm` import name that GPT Researcher (`litellm>=1.71`) uses.
   - In one venv, the package installed last overwrites the other's files, and pip doesn't report a conflict.
   - **Mitigation:** install crawl4ai after GPT Researcher so the fork wins (1.81.13 meets `>=1.71`), and add a smoke test that runs both.
   - **Fallback:** run crawl4ai as its Docker server and call its REST API.
   - The "pre-compromise" wording suggests some upstream `litellm` releases were compromised. **Check which `litellm` version actually ends up installed before running anything.**
3. **Common Crawl has no topic search.** This is a design limit, not a bug. CC is only used for archive lookups and domain listing.

### Costs per topic (estimates at §5 settings; verify with `get_costs()` in the spike)

| Item | Volume | Unit price | Estimate |
|---|---|---|---|
| GPT Researcher LLM calls (planning, learnings, query generation) | about 60–100 researchers × 3–5 calls ≈ 300–500 calls with small prompts | cheap model | **about $1–5** |
| PaperSeek LLM (query loop + ranking 1,024 × 5 sources) | about 5 × (12 + 16 ranking batches + reasons) | cheap model | **about $1–4** |
| Tavily | about 250–400 searches | $0.008/credit pay-as-you-go | **about $2–3** |
| Serper (alternative to Tavily) | same | about $1 per 1k (third-party figure) | about $0.40 |
| OpenAlex | about 300–1,000 search/list calls | search $0.001, list $0.0001; $1/day free with a key | about $0–1 |
| Common Crawl, Wayback, arXiv, Crossref, Unpaywall, PMC | | free | $0 |
| crawl4ai | local CPU and RAM | | $0 |
| **Total per topic** | | | **about $5–15** |

### Scaling limits

| Limit | Effect | What to do |
|---|---|---|
| Common Crawl index server: strict rate limits, 503 means slow down, IP blocks up to 24 h | Archive fallback is slow, about 1 request/s | Only send URLs that every other fetch method failed on; semaphore of 2. For bulk, query the Parquet columnar index locally with DuckDB (v2). |
| Wayback CDX (about 6 s between requests in cdx_toolkit) | Very slow | Last resort only |
| Semantic Scholar about 1 request/s; arXiv 3 s between requests | GPT Researcher hits 429 errors at high concurrency and fails silently | Get a Semantic Scholar key, or drop Semantic Scholar from GPT Researcher's `RETRIEVER` and let PaperSeek (which paces correctly) cover it |
| OpenAlex free budget $1/day | About 1,000 searches per day | Paid plan if usage grows |
| crawl4ai headless Chromium: about 100–300 MB per session | About 10–20 parallel pages on a 16 GB laptop | `MemoryAdaptiveDispatcher` handles this automatically |
| GPT Researcher deeper levels run one branch at a time | One deep run takes about 20–60 min | Run facets in parallel (built in); patch P1 if needed |
| Paywalls | Full text likely for about 30–50% of papers (open-access share; varies by field) | Keep metadata and abstracts for the rest. No circumvention. |
| `robots.txt` and site terms | Legal and ethical exposure | Keep crawl4ai's `check_robots_txt=True` and GPT Researcher's SSRF guard; set an identifying user agent |
| Storage | About 50–200 MB of text per topic | JSONL is fine; no database needed for the MVP |

---

## 7. Implementation plan and effort (5-person team, MVP)

| Day | Work | Who |
|---|---|---|
| 0.5 | Python 3.12, the two venvs, install order, smoke test for the `litellm` collision, keys | 1 dev |
| 1 | **Spike:** run GPT Researcher deep mode with `config/gptr.json` on one topic; measure sources, failed URLs, cost and time. Run `paperseek search --output json` on 2 sources; check for the annotations / Unpaywall field and find the bibliometric-corpus file. | 2 devs in parallel |
| 2–3 | `web_lane.py`, `paper_lane.py`, `store.py`, `run.py` (end-to-end without fallbacks) | dev A + dev B |
| 3–4 | `fulltext.py` (3-stage fallback), `archive.py` | dev B |
| 4–5 | `domains.py`; tune breadth, depth and result counts against cost and time | dev A |
| 5–6 | Run 5 real topics, fix failures, write down the measured cost and yield | both |

**Total: about 6–8 developer-days.** One week for two people; the rest of the team isn't needed.

**Deliberately excluded:**
- No queue, workers, database server, vector store, web UI, Docker Compose or Spark/Athena.
- No custom retrievers.
- No forks.

---

## 8. Open questions for the day-1 spike

1. Does PaperSeek's CLI JSON include the Unpaywall open-access PDF URL (annotations), or only `links.pdf` from the source?
2. What is the format and path of PaperSeek's bibliometric-corpus artifact (the full pool of up to 10k)? This decides whether we do P4.
3. What are GPT Researcher's actual per-run cost and wall time at breadth 6 / depth 3, and how many URLs fail?
4. Does `unclecode-litellm` 1.81.13 break any GPT Researcher provider path?

---

## Sources for external facts

- OpenAlex pricing and limits: [developers.openalex.org authentication](https://developers.openalex.org/api-reference/authentication), [OpenAlex pricing](https://help.openalex.org/access/pricing/), [API keys required announcement](https://groups.google.com/g/openalex-users/c/rI1GIAySpVQ)
- Common Crawl rate limits: [Common Crawl FAQ](https://commoncrawl.org/faq), [status page](https://status.commoncrawl.org/), [index overloading thread](https://groups.google.com/g/common-crawl/c/3QmQjFA_3y4/m/vTbhGqIBBQAJ)
- Search API pricing: [Tavily credits docs](https://docs.tavily.com/guides/api-credits), [Serper vs Tavily (costbench)](https://costbench.com/compare/serper-vs-tavily/), [search API price comparison 2026](https://toolradar.com/guides/web-search-api-pricing-for-ai-agents)
- All other claims come from the repository source at the commits listed at the top.

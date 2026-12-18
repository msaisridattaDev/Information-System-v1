# Knowledge Harvester: Integration Recommendation (revalidated)

Status: investigation complete. Nothing is built yet.
Date: 2026-12-14
Supersedes parts of [technical-investigation.md](technical-investigation.md). §6 lists what changed.
Evidence: source code at the commits listed in that document, the local `deep-research` repo, and **smoke tests run on this machine**. The scripts are in [spikes/smoke/](../spikes/smoke/) and the tested versions in [tested-versions.txt](../spikes/smoke/tested-versions.txt).

---

## 1. Recommendation in brief

1. **Don't integrate `deep-research`.** It doesn't do continuous knowledge acquisition: it is a fixed-depth recursion. It is TypeScript and keeps only short LLM summaries, never page content. GPT Researcher already contains the same algorithm in Python. We take two ideas from it (§2.4).
2. **None of the five codebases does continuous acquisition with gap detection.** The loop we need is about 150 lines of our own code. It sits on top of the components that already exist, and it replaces GPT Researcher's deep mode instead of wrapping it.
3. **Everything runs in one Python 3.12 environment** with no subprocesses: GPT Researcher, crawl4ai, `cdx_toolkit` and **PaperSeek as a library**. Tested: `uv pip check` reports "All installed packages are compatible", and every smoke test still passes.
4. **Use PaperSeek's source adapters and citation expansion directly, without its LLM workflow.** Both are tested and work with no LLM and no API key.
5. **Removed from the earlier plan:**
   - the second virtual environment and the PaperSeek CLI subprocess;
   - GPT Researcher's deep mode;
   - crawl4ai sitemap seeding as a main component;
   - the Common Crawl index as the first archive fallback (it was failing during testing).
6. **Custom code: about 550 lines in 6 files. Effort: about 5–7 developer-days.**

---

## 2. The `deep-research` repository

### 2.1 What it is

- A local clone of `github.com/dzhng/deep-research` (TypeScript, Node 22). The last upstream commit is `1f8f3e2` (2026-04-11).
- Local, uncommitted changes:
  - 5 modified files (+183 lines).
  - 12 new files. Most are commerce-specific consolidation and report scripts.
- The core logic is [src/deep-research.ts](../../../Commerce%20Research/deep-research/src/deep-research.ts) (435 lines).

### 2.2 How it runs

```
deepResearch(query, breadth, depth, learnings, visitedUrls)        deep-research.ts:300
  generateSerpQueries(query, learnings) -> ≤ breadth queries (LLM)  :172
  pLimit(FIRECRAWL_CONCURRENCY=2) over the queries:
    searchWeb(q)                                                    :52
      Firecrawl search limit 5, with markdown   (upstream)
      | Codex CLI --search: one LLM synthesis    (local addition)
      | OpenAI Responses web_search: one synthesis (local addition)
    processSerpResult() -> ≤3 learnings + follow-up questions (LLM) :212
    onCheckpoint(started/completed)                                  (local addition)
    if depth>1: recurse with breadth=ceil(breadth/2), depth-1,
                query = researchGoal + follow-up questions
  return {learnings, visitedUrls}
writeFinalReport(learnings)                                          (report)
```

Local additions:
- [src/batch-run.ts](../../../Commerce%20Research/deep-research/src/batch-run.ts) saves checkpoints and supports resuming.
- [scripts/resume-research.ps1](../../../Commerce%20Research/deep-research/scripts/resume-research.ps1) runs a fixed list of sessions one after another.

### 2.3 Does it do continuous knowledge acquisition? No.

| Capability | Present? | Evidence |
|---|---|---|
| Follow-up queries based on earlier findings | Yes | `processSerpResult` returns `followUpQuestions`; the next level's query is built from them (`:362`) |
| Recursive discovery | Yes, but bounded | Stops when `depth` reaches 0; breadth halves at each level |
| Explicit knowledge-gap detection | **No** | There is no model of what is covered. The only "gap" logic is one sentence in the resume prompt (`batch-run.ts`: "investigate new companies, gaps, and unfinished directions") |
| Keeps exploring until coverage stops improving | **No** | No novelty or saturation measure. A finished session returns early: "already complete; preserving outputs" |
| Resume | Partly | A resumed run restarts the **whole tree**, with all earlier learnings pasted into the prompt. Completed branches aren't skipped, and the prompt keeps growing until `trimPrompt` cuts it |
| Keeps raw content | **No** | Keeps at most 3 learnings per query plus URLs. On the two local search paths, one LLM-written summary is attached to the first URL and the other URLs get no content (`:79-86`, `:143-150`) |
| URL dedup | **No** | `visitedUrls` is collected but never used to skip anything |
| Volume per query | Low | Firecrawl `limit: 5` |
| Error handling | Silent | A failed branch returns `{learnings: [], visitedUrls: []}` (`:415`) |

### 2.4 Compared with GPT Researcher

**It's the same algorithm.** GPT Researcher's `skills/deep_research.py` uses the same structure: `researchGoal`, `followUpQuestions`, `learnings`, breadth halving and depth recursion.

| | deep-research (TypeScript) | GPT Researcher deep mode |
|---|---|---|
| Branches run in parallel | **Yes.** The recursion runs inside the `pLimit` slot, with a new limiter at each level | No. Deeper levels run one after another (`deep_research.py:541-565`) |
| Search sources | Firecrawl, or an LLM web-search summary | 20+ retrievers, including scholarly ones |
| Raw page text kept | No | Yes (`research_sources`) |
| Language | TypeScript | Python, the same as crawl4ai, PaperSeek and `cdx_toolkit` |
| Checkpoint events | Yes (local addition) | No |

**Ideas worth copying** (about 30 lines of Python, no code reuse):
1. Run each branch's recursion in parallel under a concurrency limit.
2. Emit `onCheckpoint(started/completed)` events into an atomically written checkpoint file for resuming.

**Integration risks if we used it anyway:**
- A second runtime (Node) and a subprocess or HTTP layer.
- Its own LLM abstraction: the Vercel AI SDK v4 plus a local workaround for GPT-5.6 parameters.
- Firecrawl costs money.
- It discards raw content, which defeats our main goal.

**Repo health** (smoke-tested):
- `tsc --noEmit` passes.
- `zod-to-json-schema` is imported by the local `generate-object.ts` but isn't declared in `package.json`. It resolves only as a dependency of a dependency (`@ai-sdk/ui-utils`).

---

## 3. Smoke-test evidence (this machine, 2026-12-14; no paid APIs or LLM calls)

Environment: a uv-managed Python 3.12.16 venv in the scratchpad. The system Python is 3.10.8.

| # | Test | Result | What it changes |
|---|---|---|---|
| S0 | gpt-researcher 0.17.0 installed **first**, then crawl4ai 0.9.6 + `cdx_toolkit` | Both `litellm` 1.113.4 and `unclecode-litellm` 1.81.13 are installed. **They share 1,723 file paths under `litellm/`**, so that folder is now a mix of two versions. pip printed no warning. All imports still work. | Dormant on our path. GPT Researcher only imports `litellm` for the `litellm:` provider (`llm_provider/generic/base.py:333`). crawl4ai only imports it inside its LLM-extraction functions (`utils.py:1854`). **Rule: never use either path.** |
| S0b | PaperSeek 1.0.0b6 installed into the **same** venv | Minor downgrades: httpx 0.29→0.28.1, pydantic 2.14.4→2.13.4, sqlalchemy 2.1→2.0.51, plus fastapi and uvicorn. `uv pip check`: all compatible. S1–S7 rerun with identical results. | **One venv; no subprocess** |
| S1 | GPT Researcher retrievers, no keys | OpenAlex: 10 results in 1.9–2.6 s, with PDF links. arXiv: 10 results in 0.5–6.4 s. **Semantic Scholar: HTTP 429 on the first keyless request; GPT Researcher reported 0 results instead of an error.** | Remove Semantic Scholar from GPT Researcher, or get a key |
| S1b | GPT Researcher `Scraper` (bs) | 3 of 4 succeeded in 2–6 s. Wikipedia: 45,130 characters. 404 rejected correctly. **arXiv `/abs/` and `/pdf/` returned only 1,241 characters** (abstract only, via `ArxivScraper`) | Fix with a runtime patch (S7) |
| S2 | GPT Researcher PDF scraper (`PyMuPDFScraper` in the PyPI release; `PDFScraper` on GitHub `main`) on arXiv PDFs | **164,477 and 60,515 characters (full text)** in 2–9 s | The PyPI release differs from GitHub `main`; pin the PyPI version |
| S3 | Common Crawl CDX (`index.commoncrawl.org`) | `collinfo.json` OK (130 indexes, newest CC-MAIN-2026-47). **4 of 5 index queries returned 502 or 504 after 6–11 s each.** `cdx_toolkit` with `source="cc"` hung for more than 280 s | **Common Crawl can't be the first archive fallback.** Try it last, with short timeouts |
| S3b | Wayback through `cdx_toolkit` (`source="ia"`) | 2 captures in 3.8 s; content (37,827 bytes) in 14.7 s total | **Wayback is the first archive fallback** |
| S4 | crawl4ai `arun_many` + `MemoryAdaptiveDispatcher`, `check_robots_txt=True` | 4 URLs in 9.5–10.3 s. Distill (JavaScript-heavy): 72,254 characters. Read the Docs: 8,973. **Nature returned `success=True` with only 211 characters** (paywall or bot page). The invalid host failed cleanly | crawl4ai output needs a minimum length plus GPT Researcher's block-page checks |
| S4b | crawl4ai `AsyncUrlSeeder(source="sitemap", bm25)` | distill.pub: **0 URLs** (no sitemap). Read the Docs: 36 URLs, of which BM25 kept 35 (scores barely differ: about 0.5) | Seeding is weak; it becomes optional |
| S4c | crawl4ai `BestFirstCrawlingStrategy` + `KeywordRelevanceScorer` | max_pages 3, depth 1: **3 pages, 144,157 characters in 13.7 s**; the scorer picked the GNN link. **max_pages 15, depth 2: hung for more than 300 s with no output** | Use best-first crawling to explore websites, but always inside `asyncio.wait_for` |
| S5 | PaperSeek adapters called directly, no LLM, no keys | **OpenAlex: 100 hits in 3.6–4.4 s** (81 abstracts, 46 PDF links, 97 DOIs, 112,710 total matches). Crossref: 97–100 hits in 6–12 s (DOIs; 20 abstracts). arXiv: 0 hits with plain text; **with `all:` field syntax, 50 hits, all with PDFs.** An arXiv 429 was retried automatically | PaperSeek's sources become a library; convert queries to arXiv syntax ourselves |
| S6 | PaperSeek `CitationPipeline` on OpenAlex, no LLM | **10 seeds led to 199 new papers in 13.5 s.** The sample shows drift ("Q-learning", "MeSH", "What Is an Ontology?") | Citation expansion is useful but needs a relevance score |
| S7 | GPT Researcher config JSON + runtime patch `Scraper.get_scraper` (arXiv → PDF scraper) | Config loaded: retrievers, `max_results=20`, `CONTEXT_FILTER=keyword`, workers 30, models. Patch: `/pdf/` gave 60,515 characters; **`/abs/` gave 4,613 because the URL wasn't rewritten** | The patch must also rewrite `/abs/` to `/pdf/` (about 8 lines) |
| S8 | PaperSeek's full-pool output (code inspection) | Every run writes `candidate_pool.jsonl`, `bibliometric_corpus.json` and `citation_map.json` under `<db>/artifacts/runs/<run_id>/` (`final_result.py:213-228`). The CLI JSON contains only `item.record`, without the Unpaywall annotations (`cli.py:402`) | Answers open questions 1 and 2. Only matters if we ever run PaperSeek's LLM workflow |

**Not tested** (needs paid keys or LLM spend):
- A full GPT Researcher `conduct_research()` run end to end.
- Tavily.
- The quality of the gap-finding prompt.
- PubMed, and Semantic Scholar with a key.
- Best-first crawling beyond 3 pages.

These form the day-1 spike, at an estimated cost of about $1.

---

## 4. Revalidated architecture

### 4.1 What changed and why

| Earlier plan | Now | Evidence |
|---|---|---|
| GPT Researcher deep mode for recursion | **Our own frontier loop** that calls GPT Researcher's normal `conduct_research()` for each query | Deep mode is bounded, runs deeper levels one at a time and has no gap step (§2.4). The loop adds parallel branches, gap detection, novelty-based stopping and resume |
| PaperSeek CLI in a second venv, run as a subprocess | **PaperSeek adapters and `CitationPipeline` imported directly** | S0b, S5, S6 |
| PaperSeek's LLM workflow (12 iterations + ranking) | Not used. Our loop's LLM step writes the queries | Avoids a second LLM stack and its cost; adapters cover the retrieval |
| Archive: Common Crawl, then Wayback | **Wayback first, then Common Crawl** with a 20 s timeout and a circuit breaker | S3, S3b |
| crawl4ai sitemap seeding for website exploration | **Best-first crawl of the top domains** (optional, round ≥ 2), with a wall-clock limit | S4b, S4c |
| GPT Researcher scraper unchanged | **8-line runtime patch** routing arXiv to the PDF scraper | S1b, S2, S7 |
| Semantic Scholar in GPT Researcher | Removed unless we get a key | S1 |
| Facet expansion through `litellm.acompletion` | `gpt_researcher.utils.llm.create_chat_completion` (`utils/llm.py:41`) | Uses GPT Researcher's configured provider and stays clear of the `litellm` mix |

### 4.2 Data flow

```
harvester/loop.py  topic  (+ --resume out/<slug>)
  frontier = seed_queries(topic)                       1 LLM call
  repeat until stop:                                   one round
    batch = frontier.pop(K)                            e.g. K = 8 queries
    asyncio.gather over batch (Semaphore N):
      ├─ web_node(q):    GPTResearcher(q, report_type="research_report",
      │                     config_path=gptr.json, visited_urls=SHARED_SET)
      │                  .conduct_research()   -> get_research_sources()  (raw text)
      │                  failed = visited_urls - sourced_urls
      └─ paper_node(q):  OpenAlexSource / CrossrefSource / ArxivSource(all: syntax)
                         [/ PubMedSource / SemanticScholarSource with keys]
                         .search(SourceSearchRequest(q, limit=100))  -> PaperRecords
    papers: CitationPipeline on the top new papers (by BM25 vs topic), depth 1-2
    fulltext(failed URLs + paper PDF links):
         GPT Researcher Scraper (bs + patched arXiv/PDF)
         -> crawl4ai arun_many (JS, robots-aware) + quality check
         -> Wayback (cdx_toolkit "ia") -> Common Crawl (20 s timeout, breaker)
    store.add(...)  dedup by canonical URL / DOI / content hash; BM25 score per doc
    novelty = new_docs / docs_seen_this_round
    gap step (1 LLM call per round): topic + explored queries + titles of new docs
         -> {learnings, uncovered_subtopics, next_queries}
    frontier += next_queries not near-duplicates of explored (normalized-string check)
    checkpoint.json (atomic): frontier, explored, stats, cost
  stop when: frontier empty | rounds ≥ R | cost ≥ $B | novelty < 5% for 2 rounds
  optional (round ≥ 2): best-first crawl of top-5 domains by doc count,
                        max_pages 10, wait_for 120 s each
```

Only the **gap step** is new behaviour. Everything else is code that already exists, called in a loop.

### 4.3 Files

| File | Contents | Reuses | Lines |
|---|---|---|---|
| `harvester/loop.py` | `main()`: CLI, seed, rounds, stop rules, checkpoint and resume (the atomic-write idea from `batch-run.ts`), gap step, cost tally from `researcher.get_costs()` | `create_chat_completion` | ~150 |
| `harvester/nodes.py` | `web_node(q, shared_visited)`, `paper_node(q)`, `expand_citations(papers)`, `to_arxiv_query(q)` | GPT Researcher, PaperSeek adapters, `CitationPipeline` | ~120 |
| `harvester/fulltext.py` | `fetch_all(urls)` in 4 stages with quality checks (min 500 characters, GPT Researcher `_looks_like_block_page`) | GPT Researcher `Scraper`, crawl4ai, `cdx_toolkit` | ~120 |
| `harvester/store.py` | JSONL documents and papers, SQLite seen-sets, URL canonicalization, `rank_bm25` score per document (already installed by crawl4ai) | | ~90 |
| `harvester/patches.py` | arXiv `/abs/` → `/pdf/` rewrite plus PDF-scraper routing; startup check that refuses to run with `litellm:` providers | | ~30 |
| `harvester/prompts.py` | Seed prompt and gap prompt (JSON output) | | ~40 |
| `config/gptr.json` | `RETRIEVER=tavily,openalex,arxiv,pubmed_central`, `MAX_SEARCH_RESULTS_PER_QUERY=20`, `CONTEXT_FILTER=keyword`, `MAX_SCRAPER_WORKERS=30`, cheap model for all three LLM roles | | — |

**Total: about 550 lines.**
- No forks.
- One venv: Python 3.12; `gpt-researcher==0.17.0`, `crawl4ai==0.9.6`, `cdx-toolkit==0.9.39`, `paperseek==1.0.0b6`. Install in that order.
- One extra step: `playwright install chromium`.

### 4.4 Estimated cost per topic (unchanged order of magnitude)

Example run: 10 rounds × 8 queries = 80 nodes.

| Item | Estimate |
|---|---|
| GPT Researcher planning (1 call per node) + gap step (1 per round) | about 90 small LLM calls, **$0.50–3** |
| Tavily | about 80 nodes × ~4 sub-queries = 320 credits ≈ **$2.60** |
| OpenAlex | about 400 calls, within the free $1/day with a key |
| Crossref, arXiv, Wayback, Common Crawl | free |

**Total: about $3–7 per topic.** This is lower than before because PaperSeek's LLM ranking is gone.

---

## 5. Risks still open, in priority order

1. **Common Crawl index availability.** It failed in 4 of 5 attempts during testing. Mitigation: try it last, with a circuit breaker. Querying the Parquet columnar index with DuckDB is the v2 route and is untested.
2. **`litellm` folder mixing two versions.** Dormant on our path, but easy to break. Mitigation: the startup check in `patches.py`, and keep everything pinned.
3. **crawl4ai deep crawl hangs** (S4c). Mitigation: `asyncio.wait_for` and `page_timeout`; keep the feature optional.
4. **Relevance drift** from citation expansion (S6) and the gap step. Mitigation: store a BM25 score per document, and seed citations only from documents above a threshold. Don't delete low-scoring documents.
5. **The PyPI release and GitHub `main` of GPT Researcher differ** (S2). Mitigation: pin 0.17.0 and test against that.
6. **The gap step's quality isn't proven.** The day-1 spike measures new documents and new domains per round.

---

## 6. Changes to technical-investigation.md

- §2.3 and §8, open questions 1–2: **resolved** (S8).
- §4 and §5: the second venv, `paper_lane.py` subprocess, `domains.py` seeder and use of GPT Researcher deep mode are **replaced** by §4 here.
- §6 blocker 2: the collision is **confirmed and quantified** (1,723 shared paths). It doesn't break our path.
- §6 scaling: Common Crawl index reliability is **worse than assumed** (S3).
- New finding: arXiv returned abstract-only text inside GPT Researcher (S1b), fixed by the patch.

---

## 7. Plan (5–7 developer-days, two people)

| Day | Work |
|---|---|
| 0.5 | Set up the venv following S0/S0b; rerun `spikes/smoke/*` as the acceptance check |
| 1 | **Paid spike (about $1):** run one GPT Researcher `conduct_research()` node on Tavily + OpenAlex; collect raw sources and failed URLs; test the gap prompt by hand on its output |
| 2–3 | `nodes.py`, `store.py`, `patches.py`; a single-round loop working end to end |
| 3–4 | `fulltext.py` (4 stages), then multi-round `loop.py` with checkpoint and resume |
| 5 | Stop rules and cost limits; run 3 real topics and record new documents per round, cost and time |
| 6–7 | Buffer: optional best-first domain crawl; tuning |

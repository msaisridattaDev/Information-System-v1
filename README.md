# Knowledge Harvester

An internal tool. Give it a topic and it keeps collecting web pages, papers and full texts in rounds. After each round it detects knowledge gaps and searches them, until new results dry up or the budget runs out. It collects knowledge; it does not write reports.

It is a thin loop (about 900 lines) over reused libraries:

| Job | Reused component |
|---|---|
| Web search, LLM sub-query planning, scraping, PDF extraction | GPT Researcher 0.17 (`GPTResearcher.conduct_research`, `Scraper`) |
| Papers: OpenAlex, Crossref, arXiv, PubMed (+ Semantic Scholar with a key) | PaperSeek 1.0.0b6 source adapters, used as a library |
| Citation expansion (references + citing works) | PaperSeek `CitationPipeline` over OpenAlex |
| Open-access PDFs for DOI-only papers | PaperSeek `UnpaywallClient` (set `UNPAYWALL_EMAIL`) |
| JavaScript / bot-walled pages | crawl4ai `arun_many` + `MemoryAdaptiveDispatcher` |
| Archived copies of dead or blocked pages | `cdx_toolkit`: Wayback first, then Common Crawl (with a circuit breaker) |

Background and evidence: [docs/integration-recommendation.md](docs/integration-recommendation.md).

## Setup (once, Windows)

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1   # uv, Python 3.12, .venv, deps, Chromium
copy .env.example .env                               # optional keys only; no API key needed with Codex
codex login                                          # once: sign in with ChatGPT (skip if already signed in)
```

**LLM (`--llm`).** The seed queries, gap step and learnings need an LLM. Choose one:
- `codex` (default when the Codex CLI is found): runs `codex exec` with your ChatGPT sign-in, the same way
  `deep-research` does. No API key. The CLI is found via `CODEX_CLI`, then `codex` on PATH, then the binary
  bundled with the VS Code ChatGPT extension. Model: `--codex-model` / `CODEX_MODEL` (default `gpt-5.6-sol`).
  About 15-60 s per call, 2 calls per round. The web lane uses GPT Researcher's search and scraper without
  its own LLM query planning (GPT Researcher can only call an API).
- `gptr`: GPT Researcher's LLM settings in `config/gptr.json`, needs `OPENAI_API_KEY`. Adds LLM query planning in the web lane.
- `none`: no LLM at all (see no-LLM mode below).

## Run

```powershell
.venv\Scripts\python -m harvester "graph neural networks for drug discovery"
.venv\Scripts\python -m harvester "graph neural networks for drug discovery" --rounds 10   # continue: same topic resumes
.venv\Scripts\python -m harvester --resume out\graph-neural-networks-for-drug-discovery
.venv\Scripts\python -m harvester --help                                                   # every knob
```

Ctrl-C is safe. Progress is committed after every query, so rerunning the same command picks up where it stopped. Each invocation runs up to `--rounds` more rounds.

**Stop rules.** A run stops at the first of these:
- `--rounds` reached;
- `--budget-usd` reached (LLM spend, as estimated by GPT Researcher);
- no pending queries left;
- two rounds in a row where fewer than `--novelty-threshold` (default 5%) of retrieved items were new.

**No-LLM mode.** If the LLM check at startup fails (for example an expired key), the run carries on without the LLM:
- the web lane uses GPT Researcher's retrievers and scraper, without query planning;
- gap detection switches to recurring new key phrases;
- no learnings are extracted.

## One round

```
claim N queries from the frontier
  in parallel per query:  web lane (GPT Researcher)  +  paper lane (PaperSeek adapters)
citation expansion from the round's most relevant OpenAlex papers
full text: paper PDFs + pages that failed  ->  HTTP scraper -> browser -> Wayback -> Common Crawl
gap step (1 LLM call): learnings + missing sub-topics -> new queries (near-duplicates rejected)
record round stats (new items / retrieved = novelty), commit
```

## Output: `out/<topic-slug>/`

| File | Contents |
|---|---|
| `harvest.db` | SQLite: the source of truth and the checkpoint (docs, papers, queries, url_queue, learnings, gaps, rounds, meta) |
| `documents.jsonl` | Full text of every page and paper: url, title, text, fetch_method (http/browser/wayback/commoncrawl), relevance, origin query, round |
| `papers.jsonl` | Paper metadata, including papers without full text: DOI, arXiv, OpenAlex id, abstract, PDF link, providers, via search or citation, relevance |
| `learnings.jsonl`, `gaps.jsonl` | Outputs of the gap step |
| `queries.jsonl`, `rounds.jsonl` | Every query explored, and stats per round |
| `run.log` | Console log |

**Dedup:**
- documents by canonical URL (tracking parameters and `www` stripped; arXiv `abs`/`pdf`/version folded) and by content hash;
- papers by DOI, then arXiv id, then normalized title (providers are merged);
- queries by token-set similarity (Jaccard ≥ 0.75).

`relevance` is the share of topic words found in an item. It is used to rank and to pick citation seeds, never to delete anything.

## Settings

- **Web search:** without `TAVILY_API_KEY` it uses DuckDuckGo, which is free but rate-limited. Override with `HARVEST_WEB_RETRIEVERS`.
- **Models:** set in `config/gptr.json`. Any GPT Researcher provider string except `litellm:` works (see "Known constraints").
- **Free scholarly-API limits:** OpenAlex without a key allows $0.10/day of usage, roughly 100 searches. Set `OPENALEX_API_KEY` (free) for $1/day.

## Known constraints

- gpt-researcher and crawl4ai both install a Python module named `litellm`. The harvester never imports it and refuses `litellm:` model strings. `harvester/patches.py` explains why.
- GPT Researcher sends arXiv links to an abstract-only scraper. `harvester/patches.py` reroutes them to the PDF scraper (full text).
- The Common Crawl index server returned 502/504 for 4 of 5 requests during testing. It is tried last and switched off for the rest of the run after 3 failures.
- Paywalled papers keep metadata and abstract only. Nothing tries to get around paywalls; crawl4ai respects robots.txt.

## Tests

```powershell
.venv\Scripts\python -m pytest -q tests
```

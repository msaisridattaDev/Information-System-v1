"""The continuous knowledge-acquisition loop. The only new behaviour in the
project lives here: rounds over a query frontier, a knowledge-gap step that
refills the frontier, and stop rules. Everything it calls is reused code."""
from __future__ import annotations

import asyncio
import json
import logging
import time

from . import patches, prompts
from .config import Settings
from .fulltext import fetch_all
from .nodes import PaperLane, web_node, web_node_lite
from .store import Store, tokens

log = logging.getLogger("harvester")

# Words too generic to make a useful search lead in lexical (no-LLM) gap detection.
_GENERIC = frozenset(
    "state art learning machine deep model models method methods approach approaches results data paper "
    "proposed performance analysis study studies show shows novel task tasks framework frameworks recent "
    "challenges applications application survey review work works existing different various significant "
    "high large however important number used provide provides including current future research article "
    "http https www doi org com journal volume pages university information system systems process "
    "experimental experiment experiments result based using use new one two first also well can may "
    "effective effectively improve improved improves accuracy evaluation dataset datasets benchmark "
    "not only powerful tool tools accurate key promising widely field fields area areas each consistently outperform outperforms "
    "our we us demonstrate demonstrates edu abstract world real proposes present presents".split())


def _stem(t: str) -> str:
    return t[:-1] if len(t) > 4 and t.endswith("s") and not t.endswith("ss") else t


class Harvester:
    def __init__(self, cfg: Settings):
        from gpt_researcher.config import Config

        patches.apply(cfg.gptr_config)
        self.cfg = cfg
        self.store = Store(cfg.db_path, topic_terms=set(tokens(cfg.topic)))
        self.gcfg = Config(str(cfg.gptr_config))
        self.papers = PaperLane(cfg) if (cfg.papers or cfg.citations or cfg.unpaywall_email) else None
        self.cost = float(self.store.get("cost", 0.0))
        self.web_sem = asyncio.Semaphore(cfg.web_concurrency)
        self.llm_ok = cfg.llm != "none"   # seed / gap / learnings LLM
        self.gptr_ok = cfg.llm == "gptr"   # GPT Researcher's own LLM (query planning in the web lane)

    async def preflight(self) -> None:
        """One tiny LLM call. Without a working LLM the run continues in no-LLM mode:
        retriever-only web lane and lexical gap detection."""
        if not self.llm_ok:
            log.info("LLM: none (lexical gap detection)")
            return
        try:
            data = await asyncio.wait_for(self.llm_json('Reply with only this JSON: {"ok": true}'),
                                          timeout=self.cfg.codex_timeout if self.cfg.llm == "codex" else 90)
        except asyncio.TimeoutError:
            data = {}
        self.llm_ok = bool(data.get("ok"))
        self.gptr_ok = self.gptr_ok and self.llm_ok
        if not self.llm_ok:
            hint = ("run `codex login` (ChatGPT sign-in)" if self.cfg.llm == "codex"
                    else "check the key in .env / config/gptr.json")
            log.warning("LLM unavailable (%s). Continuing in no-LLM mode: web lane without query planning, "
                        "lexical gap detection, no learnings.", hint)
        else:
            log.info("LLM: %s", f"codex {self.cfg.codex_model} via ChatGPT sign-in" if self.cfg.llm == "codex"
                     else f"GPT Researcher config ({self.gcfg.fast_llm})")

    async def codex_json(self, prompt: str) -> dict:
        """`codex exec` with the user's ChatGPT sign-in, as deep-research does. Runs in an empty temp
        folder with a read-only sandbox; API keys are removed from its environment so Codex uses the
        sign-in rather than a (possibly expired) key."""
        import json_repair
        import os
        import tempfile

        cfg = self.cfg
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "OPENAI_KEY")}
        with tempfile.TemporaryDirectory(prefix="harvest-codex-") as tmp:
            out = os.path.join(tmp, "out.txt")
            proc = await asyncio.create_subprocess_exec(
                cfg.codex_cli, "exec", "--ephemeral", "--ignore-rules", "--skip-git-repo-check",
                "--sandbox", "read-only", "-C", tmp, "-m", cfg.codex_model,
                "-c", f'model_reasoning_effort="{cfg.codex_effort}"', "-o", out, "-",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE, env=env)
            try:
                _, err = await asyncio.wait_for(
                    proc.communicate((prompt + "\n\nReturn only the JSON object, no prose.").encode()),
                    timeout=cfg.codex_timeout)
            except asyncio.TimeoutError:
                proc.kill()
                raise
            if proc.returncode != 0:
                raise RuntimeError(f"codex exited {proc.returncode}: {err.decode(errors='replace')[-300:]}")
            with open(out, encoding="utf-8") as f:
                data = json_repair.loads(f.read())
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------------ LLM (GPT Researcher's helper)
    async def llm_json(self, prompt: str) -> dict:
        import json_repair
        from gpt_researcher.utils.llm import create_chat_completion

        if self.cfg.llm == "codex":
            try:
                return await self.codex_json(prompt)
            except Exception as exc:
                log.warning("codex call failed: %s: %s", type(exc).__name__, str(exc)[:300])
                return {}

        def add_cost(c: float) -> None:
            self.cost += c or 0.0

        try:
            text = await create_chat_completion(
                messages=[{"role": "user", "content": prompt}], model=self.gcfg.fast_llm_model,
                llm_provider=self.gcfg.fast_llm_provider, max_tokens=self.gcfg.fast_token_limit,
                llm_kwargs=self.gcfg.llm_kwargs, cost_callback=add_cost, temperature=0.4)
            data = json_repair.loads(text)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            log.warning("LLM call failed: %s: %s", type(exc).__name__, str(exc)[:200])
            return {}

    # ------------------------------------------------------------------ main loop
    async def run(self) -> str:
        s, cfg = self.store, self.cfg
        if s.get("topic") is None:
            s.set("topic", cfg.topic)
            s.set("round", 0)
        if (n := s.reset_running()):
            log.info("resume: %d interrupted queries returned to the frontier", n)
        await self.preflight()
        if s.get("round", 0) == 0 and s.pending_count() == 0:
            await self.seed()
        n = sum(self.store.add_query(q, "user", 0, priority=3) for q in self.cfg.user_queries)
        if n:
            log.info("queued %d of your questions first", n)
        shared_visited = set(s.all_doc_urls())  # GPT Researcher will not re-scrape these
        low_novelty, reason = 0, f"completed {cfg.rounds} rounds"

        for _ in range(cfg.rounds):
            if self.cost >= cfg.budget_usd:
                reason = f"budget reached (${self.cost:.2f} >= ${cfg.budget_usd:.2f})"
                break
            if s.pending_count() == 0:
                reason = "frontier empty: no knowledge gaps left to explore"
                break
            round_ = s.get("round", 0) + 1
            novelty, saturated = await self.round(round_, shared_visited)
            s.set("round", round_)
            s.set("cost", self.cost)
            low_novelty = low_novelty + 1 if novelty < cfg.novelty_threshold else 0
            if low_novelty >= 2:
                reason = f"saturated: novelty < {cfg.novelty_threshold:.0%} for 2 rounds"
                break
            if saturated and s.pending_count() == 0:
                reason = "gap step reports the topic is exhausted"
                break
        return reason

    async def seed(self) -> None:
        s = self.store
        s.add_query(self.cfg.topic, "seed", 0, priority=2)
        # the seed prompt sees the user's questions so its queries cover them
        topic = self.cfg.topic + ("\nQuestions to answer:\n- " + "\n- ".join(self.cfg.user_queries)
                                  if self.cfg.user_queries else "")
        data = await self.llm_json(prompts.seed(topic, self.cfg.seed_queries)) if self.llm_ok else {}
        added = sum(s.add_query(q, "seed", 0, priority=2) for q in data.get("queries", []) if isinstance(q, str))
        log.info("seeded frontier with %d queries", 1 + added)
        s.set("cost", self.cost)

    async def round(self, round_: int, shared_visited: set[str]) -> tuple[float, bool]:
        s, cfg = self.store, self.cfg
        t0, cost0 = time.time(), self.cost
        queries = s.claim_queries(cfg.queries_per_round)
        log.info("== round %d: %d queries (%d still pending)", round_, len(queries), s.pending_count())
        c = {"retrieved": 0, "new_docs": 0, "new_papers": 0}

        # 1. parallel retrieval: every query runs its web lane and paper lane at the same time
        async def handle(q: str) -> None:
            async def web():
                async with self.web_sem:
                    if self.gptr_ok:
                        return await web_node(q, cfg, shared_visited)
                    return await web_node_lite(q, cfg)

            async def papers():
                return await self.papers.search(q)

            web_res, paper_res = await asyncio.gather(
                web() if cfg.web else asyncio.sleep(0), papers() if cfg.papers else asyncio.sleep(0))
            nd = np_ = 0
            errors: list[str] = []
            if web_res:
                self.cost += web_res.cost
                for src in web_res.sources:
                    c["retrieved"] += 1
                    nd += s.add_doc(src["url"], src["raw_content"], title=src.get("title") or "", kind="web",
                                    fetch_method="http", origin_query=q, round_=round_)
                for url, why in web_res.failed.items():
                    s.queue_url(url, why or "fetch_failed", q, round_)
                if web_res.error:
                    errors.append(web_res.error)
            if paper_res:
                rows, errs = paper_res
                for row in rows:
                    c["retrieved"] += 1
                    np_ += s.add_paper(row, via="search", origin_query=q, round_=round_)
                errors += errs
            c["new_docs"] += nd
            c["new_papers"] += np_
            s.finish_query(q, round_, nd, np_, error="; ".join(errors) if (nd + np_) == 0 and errors else "")
            log.info("   %-60.60s +%d docs +%d papers%s", q, nd, np_,
                     f"  [warn: {'; '.join(errors)[:100]}]" if errors else "")

        await asyncio.gather(*(handle(q) for q in queries))

        # 2. citation expansion from this round's most relevant papers
        if cfg.citations and self.papers:
            seeds = [json.loads(r["raw"]) for r in s.citation_seeds(round_, cfg.citation_seeds)]
            try:
                rows = await self.papers.expand_citations(seeds)
                added = sum(s.add_paper(r, via="citation", origin_query="citations", round_=round_) for r in rows)
                c["retrieved"] += len(rows)
                c["new_papers"] += added
                log.info("   citations: %d seeds -> %d linked papers, %d new", len(seeds), len(rows), added)
            except Exception as exc:
                log.warning("   citations failed: %s: %s", type(exc).__name__, str(exc)[:150])

        # 3. full text for paper PDFs and for pages the web lane could not fetch
        if cfg.fulltext:
            c["new_docs"] += await self.fulltext(round_)

        # 4. knowledge-gap detection -> new queries
        saturated = await self.gaps(round_)

        novelty = (c["new_docs"] + c["new_papers"]) / max(1, c["retrieved"])
        s.record_round(round_, started=t0, finished=time.time(), queries=len(queries), retrieved=c["retrieved"],
                       new_docs=c["new_docs"], new_papers=c["new_papers"], novelty=round(novelty, 3),
                       cost=round(self.cost - cost0, 4))
        st = s.stats()
        log.info("== round %d done in %.0fs: +%d docs, +%d papers, novelty %.0f%%, round cost $%.3f | totals: "
                 "%d docs (%.1f M chars), %d papers (%d full text), %d learnings, %d pending queries, $%.2f",
                 round_, time.time() - t0, c["new_docs"], c["new_papers"], novelty * 100, self.cost - cost0,
                 st["docs"], st["doc_chars"] / 1e6, st["papers"], st["papers_fulltext"], st["learnings"],
                 st["queries_pending"], self.cost)
        return novelty, saturated

    async def fulltext(self, round_: int) -> int:
        s, cfg = self.store, self.cfg
        if self.papers and self.papers.unpaywall:  # open-access PDF for DOI-only papers
            for row in s.db.execute("SELECT key, doi FROM papers WHERE fulltext_status='no_link' AND doi!='' "
                                    "ORDER BY relevance DESC LIMIT ?", (cfg.fulltext_papers_per_round,)).fetchall():
                pdf = await self.papers.open_access_pdf(row["doi"])
                s.db.execute("UPDATE papers SET pdf_url=?, fulltext_status=? WHERE key=?",
                             (pdf, "pending" if pdf else "no_oa", row["key"]))
            s.db.commit()

        targets: dict[str, dict] = {}
        for r in s.papers_for_fulltext(cfg.fulltext_papers_per_round):
            targets.setdefault(r["pdf_url"], {"paper": r["key"], "q": r["origin_query"]})
        for r in s.pending_urls(cfg.fulltext_urls_per_round):
            targets.setdefault(r["url"], {"paper": r["paper_key"], "q": r["origin_query"], "queued": True})
        if not targets:
            return 0
        got, failed = await fetch_all(list(targets), cfg)
        new, methods = 0, {}
        for url, f in got.items():
            t = targets[url]
            new += s.add_doc(url, f.text, title=f.title, kind="paper_fulltext" if t["paper"] else "web",
                             fetch_method=f.method, origin_query=t["q"], round_=round_, paper_key=t["paper"] or "",
                             archived_at=f.archived_at)
            methods[f.method] = methods.get(f.method, 0) + 1
            if t["paper"]:
                s.mark_paper(t["paper"], "done")
            if t.get("queued"):
                s.mark_url(url, "done")
        for url in failed:
            t = targets[url]
            if t["paper"]:
                s.mark_paper(t["paper"], "failed")
            if t.get("queued"):
                s.mark_url(url, "failed")
        log.info("   full text: %d/%d fetched %s, %d new docs", len(got), len(targets), methods, new)
        return new

    async def gaps(self, round_: int) -> bool:
        s, cfg = self.store, self.cfg
        docs, papers = s.round_material(round_)
        data = await self.llm_json(prompts.gap(cfg.topic, s.explored_queries(150), s.recent_gaps(), round_,
                                               docs, papers, cfg.max_gap_queries)) if self.llm_ok else {}
        if not data.get("gaps"):
            data = {"gaps": self.lexical_gaps(round_), "learnings": data.get("learnings", [])}
        learned = s.add_learnings(round_, [x for x in data.get("learnings", []) if isinstance(x, (dict, str))])
        added = 0
        for g in data.get("gaps", [])[:cfg.max_gap_queries]:
            if not isinstance(g, dict):
                continue
            qs = [q for q in g.get("queries", []) if isinstance(q, str)][:2]
            s.add_gap(round_, str(g.get("gap", "")), str(g.get("why", "")), qs)
            added += sum(s.add_query(q, "gap", round_, priority=1) for q in qs)
        log.info("   gap step%s: %d learnings, %d gaps -> %d new queries%s", "" if self.llm_ok else " (lexical)",
                 learned, len(data.get("gaps", [])), added, " (model says saturated)" if data.get("saturated") else "")
        return bool(data.get("saturated"))

    def lexical_gaps(self, round_: int) -> list[dict]:
        """No-LLM gap detection: two-word phrases that recur in this round's new papers and
        pages but that no explored query contains yet become new queries (topic core + phrase)."""
        from collections import Counter

        s, cfg = self.store, self.cfg
        ttoks = [_stem(t) for t in tokens(cfg.topic)]
        # topic words, their stems and acronyms of consecutive topic words ("graph neural networks" -> gnn)
        acronyms = {"".join(w[0] for w in ttoks[i:j]) for i in range(len(ttoks)) for j in range(i + 2, len(ttoks) + 1)}
        stop = set(ttoks) | acronyms | {_stem(g) for g in _GENERIC}
        explored = set()
        for q in s.explored_queries(1000) + [r[0] for r in s.db.execute("SELECT query FROM queries")]:
            explored |= {_stem(t) for t in tokens(q)}
        counts: Counter = Counter()
        rows = s.db.execute("SELECT title || ' ' || COALESCE(abstract,'') FROM papers WHERE round=? UNION ALL "
                            "SELECT title || ' ' || substr(text,1,3000) FROM docs WHERE round=?", (round_, round_))
        for (text,) in rows:
            toks = [_stem(t) for t in tokens(text) if not t.isdigit()]
            counts.update({f"{a} {b}" for a, b in zip(toks, toks[1:])
                           if a != b and not ({a, b} <= explored) and not ({a, b} & stop)})
        core = " ".join(tokens(cfg.topic)[:5])  # keep the whole topic so gap queries stay on it
        return [{"gap": phrase, "why": f"recurring in {n} new items, not yet searched", "queries": [f"{core} {phrase}"]}
                for phrase, n in counts.most_common(cfg.max_gap_queries) if n >= 2]

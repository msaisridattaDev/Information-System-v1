"""CLI.

  python -m harvester "topic"                 # new run, or continue an existing one for that topic
  python -m harvester "topic" --rounds 10     # keep exploring: rerunning continues where it stopped
  python -m harvester --resume out/<slug>     # continue a run by folder
  python -m harvester --export out/<slug>     # rewrite the JSONL exports only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from dataclasses import fields
from pathlib import Path

from .config import ROOT, Settings, slugify


def parse(argv: list[str] | None = None) -> tuple[argparse.Namespace, Settings | None]:
    p = argparse.ArgumentParser(prog="python -m harvester", description="Continuous topic-driven knowledge harvester")
    p.add_argument("topic", nargs="?")
    p.add_argument("--out", type=Path, default=ROOT / "out", help="parent folder for runs (default: out/)")
    p.add_argument("--resume", type=Path, help="continue the run stored in this folder")
    p.add_argument("--export", type=Path, help="only rewrite JSONL exports for this run folder")
    defaults = Settings(topic="", out_dir=Path("."))
    for f in fields(Settings):
        if f.name in ("topic", "out_dir") or not isinstance(getattr(defaults, f.name), (bool, int, float)):
            continue
        flag = "--" + f.name.replace("_", "-")
        if isinstance(getattr(defaults, f.name), bool):
            p.add_argument(flag, dest=f.name, action=argparse.BooleanOptionalAction, default=None)
        else:
            p.add_argument(flag, dest=f.name, type=type(getattr(defaults, f.name)), default=None)
    p.add_argument("--paper-sources", help="comma list, e.g. openalex,crossref,arxiv,pubmed")
    p.add_argument("--query", action="append", default=[], metavar="Q",
                   help="your own question; repeat for several. Queued before everything else")
    p.add_argument("--llm", choices=["codex", "gptr", "none"],
                   help="codex = ChatGPT sign-in via Codex CLI (default when found), gptr = API key, none = no LLM")
    p.add_argument("--codex-model", help="model for codex exec (default gpt-5.6-sol or $CODEX_MODEL)")
    p.add_argument("--web-retrievers", help="GPT Researcher retrievers, e.g. tavily or duckduckgo,tavily")
    a = p.parse_args(argv)
    if a.export:
        return a, None

    run_dir = a.resume
    topic = a.topic
    if run_dir:
        meta = run_dir / "run.json"
        if not meta.exists():
            p.error(f"{run_dir} is not a harvester run folder")
        topic = json.loads(meta.read_text(encoding="utf-8"))["topic"]
    elif not topic:
        p.error("give a topic, --resume <folder> or --export <folder>")
    else:
        run_dir = a.out / slugify(topic)

    cfg = Settings(topic=topic, out_dir=run_dir)
    for f in fields(Settings):
        v = getattr(a, f.name, None)
        if v is not None and f.name not in ("topic", "out_dir"):
            setattr(cfg, f.name, v)
    if a.paper_sources:
        cfg.paper_sources = tuple(x.strip() for x in a.paper_sources.split(",") if x.strip())
    if a.web_retrievers:
        cfg.web_retrievers = a.web_retrievers
    if a.query:
        cfg.user_queries = tuple(q.strip() for q in a.query if q.strip())
    if a.llm:
        cfg.llm = a.llm
    if a.codex_model:
        cfg.codex_model = a.codex_model
    return a, cfg


def setup_logging(run_dir: Path) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname).1s %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(run_dir / "run.log", encoding="utf-8")):
        h.setFormatter(fmt)
        root.addHandler(h)
    logging.getLogger("harvester").setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    a, cfg = parse(argv)
    log = logging.getLogger("harvester")
    if cfg is None:
        from .store import Store
        store = Store(a.export / "harvest.db")
        print(json.dumps(store.export(a.export)))
        return 0

    setup_logging(cfg.out_dir)
    (cfg.out_dir / "run.json").write_text(json.dumps({"topic": cfg.topic}, ensure_ascii=False), encoding="utf-8")
    log.info("topic: %s | folder: %s", cfg.topic, cfg.out_dir)
    log.info("web: %s via %s | papers: %s | citations: %s | full text: %s | budget $%.2f, %d rounds x %d queries",
             cfg.web, cfg.web_retrievers, ",".join(cfg.paper_sources) if cfg.papers else "off", cfg.citations,
             cfg.fulltext, cfg.budget_usd, cfg.rounds, cfg.queries_per_round)

    from .loop import Harvester

    h = Harvester(cfg)
    reason = "interrupted"
    try:
        reason = asyncio.run(h.run())
    except KeyboardInterrupt:
        log.warning("interrupted: progress is saved; rerun the same command to continue")
    finally:
        h.store.set("cost", h.cost)
        counts = h.store.export(cfg.out_dir)
        st = h.store.stats()
        log.info("stopped: %s", reason)
        log.info("totals: %s | spend ~$%.2f", st, h.cost)
        log.info("exported %s to %s", counts, cfg.out_dir)
        h.store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

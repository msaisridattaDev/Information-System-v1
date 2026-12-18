"""The two prompts the harvester owns. Everything else is done by reused code."""
from __future__ import annotations

import datetime

SEED = """You plan an exhaustive knowledge-collection run (not a report) on this topic:
<topic>{topic}</topic>

Write {n} search queries that together cover the topic as broadly as possible. Spread them across
distinct facets: foundations and definitions; core methods and techniques; landmark and recent papers;
key people, labs and companies; datasets, benchmarks and tools; applications and case studies;
limitations, failures and criticism; history; adjacent fields; developments in {year}.
Each query is a concise search-engine string of 3-10 words. No two queries may be paraphrases.

Return only JSON: {{"queries": ["...", "..."]}}"""

GAP = """You steer a continuous knowledge-acquisition loop on this topic:
<topic>{topic}</topic>

Queries already searched (do NOT repeat or paraphrase them):
<explored>
{explored}
</explored>

Gaps already identified in earlier rounds:
<previous_gaps>
{previous_gaps}
</previous_gaps>

Material newly collected in round {round} (web pages, then papers):
<web>
{docs}
</web>
<papers>
{papers}
</papers>

Do three things:
1. "learnings": up to 10 concrete, information-dense facts from the NEW material (names, numbers, dates,
   methods), each with the source URL or paper title it came from.
2. "gaps": up to {max_gaps} important sub-topics, entities, methods, datasets, time periods, regions or
   viewpoints that are still missing or thin. Prefer specific leads that the new material mentions but
   that have not been searched (e.g. a named method, author, product or dataset).
3. For each gap, 1-2 precise search queries (3-10 words) that would fill it.
Set "saturated" to true only if you believe the topic is essentially exhausted.

Return only JSON:
{{"learnings": [{{"text": "...", "source": "..."}}],
  "gaps": [{{"gap": "...", "why": "...", "queries": ["..."]}}],
  "saturated": false}}"""


def seed(topic: str, n: int) -> str:
    return SEED.format(topic=topic, n=n, year=datetime.date.today().year)


def gap(topic: str, explored: list[str], previous_gaps: list[str], round_: int,
        docs: list, papers: list, max_gaps: int) -> str:
    doc_lines = "\n".join(f"- {d['title'] or '(untitled)'} | {d['url']}\n  {' '.join((d['snippet'] or '').split())[:600]}"
                          for d in docs) or "(none)"
    paper_lines = "\n".join(f"- {p['title']} ({p['year'] or 'n.d.'})\n  {' '.join((p['snippet'] or '').split())[:350]}"
                            for p in papers) or "(none)"
    return GAP.format(topic=topic, explored="\n".join(f"- {q}" for q in explored) or "(none)",
                      previous_gaps="\n".join(f"- {g}" for g in previous_gaps) or "(none)",
                      round=round_, docs=doc_lines, papers=paper_lines, max_gaps=max_gaps)

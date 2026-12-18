import asyncio, time
from paperseek_core.sources.contracts import SourceSearchRequest
from paperseek_core.sources.http import AsyncHttpTransport
from paperseek_core.sources.openalex import OpenAlexSource
from paperseek_core.citation import CitationPipeline
from paperseek_core.models import CitationExpansionRequest

class Obs:
    on_checkpoint = None
    def on_event(self, e): pass

async def main():
    src = OpenAlexSource(transport=AsyncHttpTransport(), api_key="", email="")
    r = await src.search(SourceSearchRequest(query="graph neural networks drug discovery", limit=50))
    t = time.time()
    out = await CitationPipeline(src, Obs()).run(CitationExpansionRequest(
        candidates=r.hits, seed_candidates=r.hits[:10], seed_count=10, per_seed=10, max_records=200, depth=2))
    seen = {h.uid for h in r.hits}
    new = [c for c in out.candidates if c.uid not in seen]
    print(f"[citation] seeds=10 -> {len(out.candidates)} candidates, {len(new)} new papers in {time.time()-t:.1f}s; warnings={out.warnings[:3]}")
    for c in new[:4]: print("    ", c.title[:90])
asyncio.run(main())

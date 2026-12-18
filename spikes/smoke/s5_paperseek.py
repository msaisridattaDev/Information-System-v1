import asyncio, time, inspect
from paperseek_core.sources.contracts import SourceSearchRequest
from paperseek_core.sources.http import AsyncHttpTransport
from paperseek_core.sources.openalex import OpenAlexSource
from paperseek_core.sources.arxiv import ArxivSource
from paperseek_core.sources.crossref import CrossrefSource
print("AsyncHttpTransport sig:", inspect.signature(AsyncHttpTransport.__init__))
async def main():
    transport = AsyncHttpTransport()
    srcs = [OpenAlexSource(transport=transport, api_key="", email=""),
            ArxivSource(transport=transport),
            CrossrefSource(transport=transport, email="")]
    q = "graph neural networks drug discovery"
    for s in srcs:
        t = time.time()
        try:
            r = await s.search(SourceSearchRequest(query=q, limit=100))
            pdf = sum(1 for h in r.hits if h.links and h.links.pdf)
            ab = sum(1 for h in r.hits if h.abstract)
            doi = sum(1 for h in r.hits if h.identifiers and getattr(h.identifiers, "doi", None))
            print(f"[{s.name}] total={r.metadata.total} hits={len(r.hits)} abstracts={ab} pdf_links={pdf} dois={doi} {time.time()-t:.1f}s lanes={s.capabilities.lanes}")
        except Exception as e:
            print(f"[{s.name}] ERROR {type(e).__name__}: {str(e)[:200]}")
    close = getattr(transport, "aclose", None) or getattr(transport, "close", None)
    if close: await close()
asyncio.run(main())

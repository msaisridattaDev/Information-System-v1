import asyncio, time, sys
from gpt_researcher.actions.retriever import get_retriever
from gpt_researcher.scraper import Scraper
from gpt_researcher.utils.workers import WorkerPool

Q = "graph neural networks for drug discovery"
for name in ["openalex", "arxiv", "semantic_scholar"]:
    cls = get_retriever(name)
    t = time.time()
    try:
        res = cls(Q).search(max_results=10)
        print(f"[{name}] {len(res)} results in {time.time()-t:.1f}s; e.g. {res[0].get('href') if res else None}")
    except Exception as e:
        print(f"[{name}] ERROR {type(e).__name__}: {e}")

async def scrape():
    urls = ["https://en.wikipedia.org/wiki/Graph_neural_network",
            "https://arxiv.org/abs/1812.08434",
            "https://arxiv.org/pdf/1812.08434",
            "https://httpbin.org/status/404"]
    s = Scraper(urls, "Mozilla/5.0 research-harvester-smoke", "bs", WorkerPool(8))
    t = time.time(); out = await s.run()
    print(f"[scraper] {len(out)}/{len(urls)} ok in {time.time()-t:.1f}s")
    for o in out: print("   ", o["url"], len(o["raw_content"]), "chars")
asyncio.run(scrape())

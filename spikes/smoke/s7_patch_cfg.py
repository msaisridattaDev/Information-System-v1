import asyncio, os, time
from urllib.parse import urlparse
os.environ.setdefault("TAVILY_API_KEY", "dummy-not-used")
from gpt_researcher import GPTResearcher
from gpt_researcher.scraper import Scraper, PyMuPDFScraper
from gpt_researcher.utils.workers import WorkerPool

r = GPTResearcher(query="test", report_type="research_report", config_path=os.path.abspath("gptr.json"))
c = r.cfg
print("[cfg] retrievers=", [x.__name__ for x in r.retrievers], "max_results=", c.max_search_results_per_query,
      "context_filter=", getattr(c, "context_filter", None), "workers=", c.max_scraper_workers, "fast_llm=", c.fast_llm)

# --- the runtime patch: send arXiv abs/pdf links to the PDF scraper (full text) ---
_orig = Scraper.get_scraper
def get_scraper(self, link):
    u = urlparse(link)
    if (u.hostname or "").endswith("arxiv.org") and u.path.startswith(("/abs/", "/pdf/")):
        return PyMuPDFScraper
    return _orig(self, link)
Scraper.get_scraper = get_scraper

async def main():
    urls = ["https://arxiv.org/abs/1812.08434", "https://arxiv.org/pdf/2012.07397"]
    t = time.time(); out = await Scraper(urls, "Mozilla/5.0 harvester-smoke", "bs", WorkerPool(4)).run()
    for o in out: print("[patched scraper]", o["url"], len(o["raw_content"]), "chars")
    print(f"  {time.time()-t:.1f}s")
asyncio.run(main())

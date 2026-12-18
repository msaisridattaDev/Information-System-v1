import asyncio, time
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.deep_crawling import BestFirstCrawlingStrategy
from crawl4ai.deep_crawling.scorers import KeywordRelevanceScorer
async def main():
    strat = BestFirstCrawlingStrategy(max_depth=1, max_pages=3, include_external=False,
              url_scorer=KeywordRelevanceScorer(keywords=["graph", "neural", "gnn", "message", "network"]))
    t = time.time()
    async with AsyncWebCrawler(config=BrowserConfig(headless=True, verbose=True)) as c:
        res = await c.arun("https://distill.pub/2021/gnn-intro/",
                  config=CrawlerRunConfig(deep_crawl_strategy=strat, cache_mode=CacheMode.BYPASS, verbose=True))
    ok = [r for r in res if r.success]
    print(f"[bff] {len(ok)}/{len(res)} pages in {time.time()-t:.1f}s, {sum(len(r.markdown.raw_markdown) for r in ok)} chars")
    for r in ok[:8]: print("    d=%s score=%.2f %s" % (r.metadata.get('depth'), r.metadata.get('score') or 0, r.url))
asyncio.run(main())

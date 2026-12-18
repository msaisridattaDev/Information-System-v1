import asyncio, time
from crawl4ai import (AsyncWebCrawler, AsyncUrlSeeder, SeedingConfig, CrawlerRunConfig,
                      BrowserConfig, CacheMode, MemoryAdaptiveDispatcher, RateLimiter)

async def main():
    t = time.time()
    async with AsyncUrlSeeder() as seeder:
        cfg = SeedingConfig(source="sitemap", query="graph neural networks", extract_head=True,
                            scoring_method="bm25", score_threshold=0.2, max_urls=200, hits_per_sec=10)
        urls = await seeder.urls("distill.pub", cfg)
    print(f"[seeder sitemap] {len(urls)} relevant URLs in {time.time()-t:.1f}s")
    for u in urls[:5]: print("    ", round(u.get("relevance_score") or 0, 3), u["url"])

    targets = ["https://distill.pub/2021/gnn-intro/",
               "https://pytorch-geometric.readthedocs.io/en/latest/",
               "https://www.nature.com/articles/s41573-019-0024-5",
               "https://example.invalid/nope"]
    t = time.time()
    async with AsyncWebCrawler(config=BrowserConfig(headless=True, verbose=False)) as crawler:
        results = await crawler.arun_many(targets,
            config=CrawlerRunConfig(cache_mode=CacheMode.BYPASS, check_robots_txt=True, verbose=False),
            dispatcher=MemoryAdaptiveDispatcher(max_session_permit=8, rate_limiter=RateLimiter()))
    print(f"[arun_many] {len(results)} results in {time.time()-t:.1f}s")
    for r in results:
        md = (r.markdown.raw_markdown if r.markdown else "") or ""
        print(f"    ok={r.success} status={r.status_code} chars={len(md)} {r.url} {'' if r.success else (r.error_message or '')[:80]}")
asyncio.run(main())

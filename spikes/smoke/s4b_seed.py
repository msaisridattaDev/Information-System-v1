import asyncio, time
from crawl4ai import AsyncUrlSeeder, SeedingConfig
async def main():
    async with AsyncUrlSeeder() as seeder:
        for dom in ["distill.pub", "pytorch-geometric.readthedocs.io"]:
            t = time.time()
            raw = await seeder.urls(dom, SeedingConfig(source="sitemap", max_urls=2000))
            t2 = time.time()
            scored = await seeder.urls(dom, SeedingConfig(source="sitemap", query="graph neural network message passing",
                        extract_head=True, scoring_method="bm25", score_threshold=0.3, max_urls=300, hits_per_sec=10, concurrency=20))
            print(f"[{dom}] sitemap {len(raw)} urls ({t2-t:.1f}s); bm25>=0.3: {len(scored)} ({time.time()-t2:.1f}s)")
            for u in sorted(scored, key=lambda x: -(x.get('relevance_score') or 0))[:3]:
                print("    ", round(u.get('relevance_score') or 0, 2), u["url"])
asyncio.run(main())

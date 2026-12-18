import sys, time, requests
src = sys.argv[1]
t = time.time()
if src == "collinfo":
    r = requests.get("https://index.commoncrawl.org/collinfo.json", timeout=30)
    print("collinfo", r.status_code, f"{time.time()-t:.1f}s", r.json()[0]["id"] if r.ok else r.text[:200]); sys.exit()
if src == "ccraw":
    r = requests.get("https://index.commoncrawl.org/collinfo.json", timeout=30); idx = r.json()[0]["id"]
    r = requests.get(f"https://index.commoncrawl.org/{idx}-index", params={"url":"en.wikipedia.org/wiki/Graph_neural_network","output":"json"}, timeout=60)
    print("cdx", idx, r.status_code, f"{time.time()-t:.1f}s", r.text[:300].replace("\n"," | ")); sys.exit()
import cdx_toolkit
cdx = cdx_toolkit.CDXFetcher(source=src)
print(src, "endpoints ready", f"{time.time()-t:.1f}s", flush=True)
caps = list(cdx.iter("en.wikipedia.org/wiki/Graph_neural_network", limit=2, filter=["status:200"]))
print(src, len(caps), "captures", f"{time.time()-t:.1f}s", flush=True)
if caps:
    c = caps[0]; print(src, c["timestamp"], len(c.content), "bytes", f"{time.time()-t:.1f}s", flush=True)

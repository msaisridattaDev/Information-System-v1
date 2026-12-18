import requests, time
from gpt_researcher.scraper import PyMuPDFScraper as PDFScraper
s = requests.Session(); s.headers["User-Agent"] = "Mozilla/5.0 research-harvester-smoke"
for u in ["https://arxiv.org/pdf/1812.08434", "https://arxiv.org/pdf/2012.07397"]:
    t = time.time(); c, imgs, title = PDFScraper(u, s).scrape()
    print(u, "->", len(c or ""), "chars in", round(time.time()-t,1), "s")

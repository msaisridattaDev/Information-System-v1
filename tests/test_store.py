from pathlib import Path

from harvester.patches import arxiv_pdf_url
from harvester.store import Store, canonical_url, paper_key, query_key, relevance, tokens


def test_canonical_url_dedupes_trivial_variants():
    a = canonical_url("http://www.Example.com/a/b/?utm_source=x&b=2&a=1#frag")
    b = canonical_url("https://example.com/a/b?a=1&b=2")
    assert a == b == "https://example.com/a/b?a=1&b=2"
    assert canonical_url("https://arxiv.org/abs/1812.08434v3") == canonical_url("https://arxiv.org/pdf/1812.08434.pdf")


def test_arxiv_pdf_rewrite():
    assert arxiv_pdf_url("https://arxiv.org/abs/1812.08434v2") == "https://arxiv.org/pdf/1812.08434v2"
    assert arxiv_pdf_url("https://arxiv.org/pdf/2012.07397") == "https://arxiv.org/pdf/2012.07397"


def test_keys_and_relevance():
    assert query_key("The GNNs for drug discovery") == query_key("drug discovery GNNs for the")
    assert paper_key(doi="https://doi.org/10.1/ABC") == "doi:10.1/abc"
    assert paper_key(arxiv="1812.08434v3") == "arxiv:1812.08434"
    assert relevance(set(tokens("graph neural networks")), "A graph and some networks") == round(2 / 3, 3)


def test_docs_dedupe_by_url_and_content(tmp_path: Path):
    s = Store(tmp_path / "h.db", topic_terms={"graph"})
    text = "graph " * 200
    assert s.add_doc("https://a.com/x", text)
    assert not s.add_doc("http://www.a.com/x/", "different " * 200)   # same URL
    assert not s.add_doc("https://b.com/y", text)                      # same content
    assert s.stats()["docs"] == 1


def test_query_frontier_near_dup_claim_and_resume(tmp_path: Path):
    s = Store(tmp_path / "h.db")
    assert s.add_query("graph neural networks drug discovery", "seed", 0)
    assert not s.add_query("drug discovery with graph neural networks", "gap", 1)  # paraphrase
    assert s.add_query("molecular property prediction benchmarks", "gap", 1, priority=1)
    claimed = s.claim_queries(1)
    assert claimed == ["molecular property prediction benchmarks"]  # higher priority first
    assert s.pending_count() == 1
    s2 = Store(tmp_path / "h.db")  # simulate restart after a crash
    assert s2.reset_running() == 1 and s2.pending_count() == 2


def test_papers_merge_providers(tmp_path: Path):
    s = Store(tmp_path / "h.db")
    row = {"title": "T", "doi": "10.1/x", "provider": "openalex", "abstract": "short"}
    assert s.add_paper(row, via="search", origin_query="q", round_=1)
    assert not s.add_paper({**row, "provider": "crossref", "abstract": "a longer abstract", "pdf_url": "http://p"},
                           via="search", origin_query="q", round_=1)
    p = s.db.execute("SELECT providers, abstract, pdf_url FROM papers").fetchone()
    assert p["providers"] == '["crossref", "openalex"]' and p["abstract"] == "a longer abstract" and p["pdf_url"] == "http://p"

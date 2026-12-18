"""SQLite store: the single source of truth for documents, papers, the query
frontier and run state. Dedup, checkpointing and resume all live here.

Every write commits immediately, so a crash or Ctrl-C loses at most the
in-flight query; on the next start ``reset_running`` puts it back in the
frontier.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_STOP = frozenset(
    "a an and are as at be by for from has have in into is it its of on or that the this to was were "
    "with what which how why who when where vs versus using use based new study review via about over "
    "their than then these those can may also more most other such between among towards toward".split()
)
_TRACKING = re.compile(r"^(utm_|fbclid$|gclid$|mc_|ref$|ref_src$|source$|__)")
_ARXIV = re.compile(r"arxiv\.org/(?:abs|pdf|html)/([^/?#]+?)(?:v\d+)?(?:\.pdf)?$", re.I)


def tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) > 2 and t not in _STOP]


def query_key(query: str) -> str:
    return " ".join(sorted(set(tokens(query))))


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def canonical_url(url: str) -> str:
    """Normalize a URL so trivially different links dedupe to one row."""
    url = (url or "").strip()
    m = _ARXIV.search(url)
    if m:
        return f"arxiv:{m.group(1).lower()}"
    try:
        p = urlsplit(url)
    except ValueError:
        return url
    host = (p.hostname or "").lower().removeprefix("www.")
    if p.port and p.port not in (80, 443):
        host = f"{host}:{p.port}"
    query = urlencode(sorted((k, v) for k, v in parse_qsl(p.query) if not _TRACKING.match(k.lower())))
    path = re.sub(r"/+$", "", p.path) or "/"
    return urlunsplit(("https" if p.scheme in ("http", "https", "") else p.scheme, host, path, query, ""))


def content_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").lower())[:50_000]
    return hashlib.sha1(norm.encode("utf-8", "ignore")).hexdigest()


def relevance(topic_terms: set[str], text: str) -> float:
    """Share of distinct topic terms present in the text (0..1). Cheap, lexical;
    used for sorting and for picking citation seeds, never for deleting."""
    if not topic_terms:
        return 0.0
    found = set(tokens((text or "")[:60_000])) & topic_terms
    return round(len(found) / len(topic_terms), 3)


def paper_key(doi: str = "", arxiv: str = "", title: str = "") -> str:
    if doi:
        return "doi:" + doi.lower().removeprefix("https://doi.org/").strip()
    if arxiv:
        return "arxiv:" + re.sub(r"v\d+$", "", arxiv.lower().split("/")[-1])
    return "title:" + " ".join(tokens(title))[:200]


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS queries (
  key TEXT PRIMARY KEY, query TEXT, source TEXT, priority INTEGER DEFAULT 0,
  status TEXT DEFAULT 'pending', round_added INTEGER, round_done INTEGER,
  new_docs INTEGER DEFAULT 0, new_papers INTEGER DEFAULT 0, error TEXT, added_at REAL);
CREATE TABLE IF NOT EXISTS docs (
  id INTEGER PRIMARY KEY, url TEXT, canonical_url TEXT UNIQUE, content_hash TEXT UNIQUE,
  title TEXT, text TEXT, text_len INTEGER, kind TEXT, fetch_method TEXT, archived_at TEXT,
  paper_key TEXT, origin_query TEXT, round INTEGER, relevance REAL, fetched_at REAL);
CREATE TABLE IF NOT EXISTS papers (
  key TEXT PRIMARY KEY, title TEXT, abstract TEXT, year INTEGER, venue TEXT, authors TEXT,
  doi TEXT, arxiv TEXT, openalex TEXT, pdf_url TEXT, landing_url TEXT, providers TEXT,
  via TEXT, origin_query TEXT, round INTEGER, relevance REAL, cited_by INTEGER,
  fulltext_status TEXT DEFAULT 'pending', raw TEXT, added_at REAL);
CREATE TABLE IF NOT EXISTS url_queue (
  canonical_url TEXT PRIMARY KEY, url TEXT, reason TEXT, status TEXT DEFAULT 'pending',
  paper_key TEXT, origin_query TEXT, round INTEGER);
CREATE TABLE IF NOT EXISTS learnings (id INTEGER PRIMARY KEY, round INTEGER, text TEXT UNIQUE, source TEXT);
CREATE TABLE IF NOT EXISTS gaps (id INTEGER PRIMARY KEY, round INTEGER, gap TEXT, why TEXT, queries TEXT);
CREATE TABLE IF NOT EXISTS rounds (
  round INTEGER PRIMARY KEY, started REAL, finished REAL, queries INTEGER, retrieved INTEGER,
  new_docs INTEGER, new_papers INTEGER, novelty REAL, cost REAL);
CREATE INDEX IF NOT EXISTS docs_round ON docs(round);
CREATE INDEX IF NOT EXISTS papers_round ON papers(round);
"""


class Store:
    def __init__(self, path: Path, topic_terms: set[str] | None = None):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.topic_terms = topic_terms or set()
        self._query_tokens = [set(r["key"].split()) for r in self.db.execute("SELECT key FROM queries")]

    # ---------- meta / state ----------
    def get(self, k: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(row["v"]) if row else default

    def set(self, k: str, v: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, json.dumps(v)))
        self.db.commit()

    # ---------- query frontier ----------
    def add_query(self, query: str, source: str, round_: int, priority: int = 0,
                  near_dup: float = 0.75) -> bool:
        """Add to the frontier unless it is (nearly) a query we already have."""
        key = query_key(query)
        toks = set(key.split())
        if len(toks) < 2 or any(jaccard(toks, other) >= near_dup for other in self._query_tokens):
            return False
        self.db.execute(
            "INSERT OR IGNORE INTO queries(key,query,source,priority,round_added,added_at) VALUES (?,?,?,?,?,?)",
            (key, query.strip(), source, priority, round_, time.time()))
        self.db.commit()
        self._query_tokens.append(toks)
        return True

    def claim_queries(self, n: int) -> list[str]:
        rows = self.db.execute(
            "SELECT key, query FROM queries WHERE status='pending' ORDER BY priority DESC, added_at LIMIT ?",
            (n,)).fetchall()
        self.db.executemany("UPDATE queries SET status='running' WHERE key=?", [(r["key"],) for r in rows])
        self.db.commit()
        return [r["query"] for r in rows]

    def finish_query(self, query: str, round_: int, new_docs: int, new_papers: int, error: str = "") -> None:
        self.db.execute(
            "UPDATE queries SET status=?, round_done=?, new_docs=?, new_papers=?, error=? WHERE key=?",
            ("failed" if error else "done", round_, new_docs, new_papers, error or None, query_key(query)))
        self.db.commit()

    def reset_running(self) -> int:
        cur = self.db.execute("UPDATE queries SET status='pending' WHERE status='running'")
        self.db.commit()
        return cur.rowcount

    def pending_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM queries WHERE status='pending'").fetchone()[0]

    def explored_queries(self, limit: int = 200) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT query FROM queries WHERE status IN ('done','failed','running') ORDER BY added_at DESC LIMIT ?",
            (limit,))]

    # ---------- documents ----------
    def has_url(self, url: str) -> bool:
        return self.db.execute("SELECT 1 FROM docs WHERE canonical_url=?", (canonical_url(url),)).fetchone() is not None

    def add_doc(self, url: str, text: str, *, title: str = "", kind: str = "web", fetch_method: str = "http",
                origin_query: str = "", round_: int = 0, paper_key: str = "", archived_at: str = "") -> bool:
        if not text or not url:
            return False
        cur = self.db.execute(
            "INSERT OR IGNORE INTO docs(url,canonical_url,content_hash,title,text,text_len,kind,fetch_method,"
            "archived_at,paper_key,origin_query,round,relevance,fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (url, canonical_url(url), content_hash(text), (title or "")[:500], text, len(text), kind,
             fetch_method, archived_at or None, paper_key or None, origin_query, round_,
             relevance(self.topic_terms, f"{title} {text}"), time.time()))
        self.db.execute("UPDATE url_queue SET status='done' WHERE canonical_url=?", (canonical_url(url),))
        self.db.commit()
        return cur.rowcount == 1

    def all_doc_urls(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT url FROM docs")]

    # ---------- URLs waiting for the full-text fallback chain ----------
    def queue_url(self, url: str, reason: str, origin_query: str, round_: int, paper_key: str = "") -> bool:
        if not url or self.has_url(url):
            return False
        cur = self.db.execute(
            "INSERT OR IGNORE INTO url_queue(canonical_url,url,reason,paper_key,origin_query,round) VALUES (?,?,?,?,?,?)",
            (canonical_url(url), url, reason, paper_key or None, origin_query, round_))
        self.db.commit()
        return cur.rowcount == 1

    def pending_urls(self, limit: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM url_queue WHERE status='pending' ORDER BY paper_key IS NULL, round LIMIT ?",
            (limit,)).fetchall()

    def mark_url(self, url: str, status: str) -> None:
        self.db.execute("UPDATE url_queue SET status=? WHERE canonical_url=?", (status, canonical_url(url)))
        self.db.commit()

    # ---------- papers ----------
    def add_paper(self, rec: dict, *, via: str, origin_query: str, round_: int) -> bool:
        """Insert a normalized paper dict (see nodes.paper_row). Existing rows only gain providers/links."""
        key = paper_key(rec.get("doi", ""), rec.get("arxiv", ""), rec.get("title", ""))
        if key == "title:":
            return False
        old = self.db.execute("SELECT providers, pdf_url, abstract FROM papers WHERE key=?", (key,)).fetchone()
        if old:
            providers = sorted(set(json.loads(old["providers"])) | {rec.get("provider", "")} - {""})
            pdf = rec.get("pdf_url", "")
            self.db.execute(
                "UPDATE papers SET providers=?, pdf_url=COALESCE(NULLIF(pdf_url,''),?), "
                "fulltext_status=CASE WHEN fulltext_status IN ('no_link','no_oa') AND ?!='' THEN 'pending' "
                "ELSE fulltext_status END, "
                "abstract=CASE WHEN length(COALESCE(abstract,''))<length(?) THEN ? ELSE abstract END WHERE key=?",
                (json.dumps(providers), pdf, pdf, rec.get("abstract", ""), rec.get("abstract", ""), key))
            self.db.commit()
            return False
        self.db.execute(
            "INSERT INTO papers(key,title,abstract,year,venue,authors,doi,arxiv,openalex,pdf_url,landing_url,providers,"
            "via,origin_query,round,relevance,cited_by,fulltext_status,raw,added_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, rec.get("title", ""), rec.get("abstract", ""), rec.get("year"), rec.get("venue", ""),
             json.dumps(rec.get("authors", [])), rec.get("doi", ""), rec.get("arxiv", ""), rec.get("openalex", ""),
             rec.get("pdf_url", ""), rec.get("landing_url", ""), json.dumps([rec.get("provider", "")]), via,
             origin_query, round_, relevance(self.topic_terms, f"{rec.get('title', '')} {rec.get('abstract', '')}"),
             rec.get("cited_by"), "pending" if rec.get("pdf_url") else "no_link", json.dumps(rec.get("raw", {})),
             time.time()))
        self.db.commit()
        return True

    def citation_seeds(self, round_: int, n: int) -> list[sqlite3.Row]:
        """Most relevant OpenAlex papers found this round, from search (not from earlier expansion)."""
        return self.db.execute(
            "SELECT * FROM papers WHERE round=? AND via='search' AND openalex!='' ORDER BY relevance DESC, "
            "cited_by DESC LIMIT ?", (round_, n)).fetchall()

    def papers_for_fulltext(self, n: int) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT key, pdf_url, origin_query FROM papers WHERE fulltext_status='pending' "
            "ORDER BY relevance DESC LIMIT ?", (n,)).fetchall()

    def mark_paper(self, key: str, status: str) -> None:
        self.db.execute("UPDATE papers SET fulltext_status=? WHERE key=?", (status, key))
        self.db.commit()

    # ---------- knowledge-gap output ----------
    def add_learnings(self, round_: int, items: Iterable[dict]) -> int:
        n = 0
        for it in items:
            text = (it.get("text") or "").strip() if isinstance(it, dict) else str(it).strip()
            if text:
                n += self.db.execute("INSERT OR IGNORE INTO learnings(round,text,source) VALUES (?,?,?)",
                                     (round_, text, (it.get("source") or "") if isinstance(it, dict) else "")).rowcount
        self.db.commit()
        return n

    def add_gap(self, round_: int, gap: str, why: str, queries: list[str]) -> None:
        self.db.execute("INSERT INTO gaps(round,gap,why,queries) VALUES (?,?,?,?)",
                        (round_, gap, why, json.dumps(queries)))
        self.db.commit()

    def recent_gaps(self, n: int = 15) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT gap FROM gaps ORDER BY id DESC LIMIT ?", (n,))]

    def round_material(self, round_: int, docs: int = 25, papers: int = 25) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
        d = self.db.execute("SELECT url,title,substr(text,1,700) AS snippet FROM docs WHERE round=? "
                            "ORDER BY relevance DESC, text_len DESC LIMIT ?", (round_, docs)).fetchall()
        p = self.db.execute("SELECT title,year,substr(abstract,1,400) AS snippet FROM papers WHERE round=? "
                            "ORDER BY relevance DESC LIMIT ?", (round_, papers)).fetchall()
        return d, p

    def record_round(self, round_: int, **fields: Any) -> None:
        cols = ["round", *fields]
        self.db.execute(f"INSERT OR REPLACE INTO rounds({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                        (round_, *fields.values()))
        self.db.commit()

    # ---------- reporting ----------
    def stats(self) -> dict[str, Any]:
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "docs": q("SELECT COUNT(*) FROM docs"),
            "doc_chars": q("SELECT COALESCE(SUM(text_len),0) FROM docs"),
            "papers": q("SELECT COUNT(*) FROM papers"),
            "papers_fulltext": q("SELECT COUNT(*) FROM papers WHERE fulltext_status='done'"),
            "queries_done": q("SELECT COUNT(*) FROM queries WHERE status='done'"),
            "queries_pending": q("SELECT COUNT(*) FROM queries WHERE status='pending'"),
            "learnings": q("SELECT COUNT(*) FROM learnings"),
            "gaps": q("SELECT COUNT(*) FROM gaps"),
            "domains": q("SELECT COUNT(DISTINCT substr(canonical_url, 9, instr(substr(canonical_url,9),'/')-1)) "
                         "FROM docs WHERE canonical_url LIKE 'https://%'"),
        }

    def export(self, out_dir: Path) -> dict[str, int]:
        """Write JSONL files next to the database (overwrites previous export)."""
        counts = {}
        for name, sql in {
            "documents": "SELECT url,title,text,text_len,kind,fetch_method,archived_at,paper_key,origin_query,"
                         "round,relevance FROM docs ORDER BY relevance DESC",
            "papers": "SELECT key,title,abstract,year,venue,authors,doi,arxiv,openalex,pdf_url,landing_url,providers,"
                      "via,origin_query,round,relevance,cited_by,fulltext_status FROM papers ORDER BY relevance DESC",
            "learnings": "SELECT round,text,source FROM learnings ORDER BY id",
            "gaps": "SELECT round,gap,why,queries FROM gaps ORDER BY id",
            "queries": "SELECT query,source,status,round_added,round_done,new_docs,new_papers,error FROM queries",
            "rounds": "SELECT * FROM rounds ORDER BY round",
        }.items():
            path = out_dir / f"{name}.jsonl"
            n = 0
            with path.open("w", encoding="utf-8") as fh:
                for row in self.db.execute(sql):
                    item = dict(row)
                    for k in ("authors", "providers", "queries"):
                        if isinstance(item.get(k), str):
                            item[k] = json.loads(item[k])
                    fh.write(json.dumps(item, ensure_ascii=False) + "\n")
                    n += 1
            counts[name] = n
        return counts

    def close(self) -> None:
        self.db.close()

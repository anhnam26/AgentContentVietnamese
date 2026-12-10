"""Local news archive: a SQLite FTS5 index over the Vietnamese news corpus the group collected.

The corpus (Hugging Face dataset anhnam26/AgentContentVietnamese-data, folder
DataProcessed/pretrain_ready/clean) was gathered to pretrain the 110M model. Here it is reused as an
offline knowledge base: the agent can look up background and history without going online.
The articles are older crawls without URLs or dates, so they are background only, never "news".
"""

from pathlib import Path
import os
import re
import sqlite3

HF_DATASET = "anhnam26/AgentContentVietnamese-data"
HF_CLEAN_PREFIX = "DataProcessed/pretrain_ready/clean/"
INSTALL_HINT = "pip install -r requirements-optional.txt"
COLUMNS = ["id", "source", "category", "subcategory", "source_path", "text"]

# Original text lives in `articles`; `docs` is a contentless FTS index over an accent-folded copy
# (unicode61 strips tone marks but keeps "đ", so "đ" is folded to "d" before indexing and querying).
SCHEMA = """
CREATE TABLE articles (rowid INTEGER PRIMARY KEY, doc_id TEXT, title TEXT, body TEXT, source TEXT,
                       category TEXT, path TEXT);
CREATE VIRTUAL TABLE docs USING fts5(title, body, content='', tokenize='unicode61 remove_diacritics 2');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def fold(text):
    return (text or "").replace("đ", "d").replace("Đ", "D")


class ArchiveError(RuntimeError):
    pass


def split_title(text):
    """Crawled files start with the headline on the first line."""
    text = (text or "").strip()
    first, _, rest = text.partition("\n")
    if len(first) <= 200 and rest.strip():
        return first.strip(), rest.strip()
    return first[:120].strip(), text


def match_query(query, operator="OR"):
    """Turn free text into a safe FTS5 query: every word quoted, joined with OR (BM25 ranks them) or AND."""
    words = [w for w in re.findall(r"\w+", query or "") if len(w) > 1 or w.isdigit()]
    if not words:
        raise ArchiveError("Truy vấn rỗng")
    return f" {operator} ".join(f'"{fold(w)}"' for w in words[:24])


class Archive:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.exists():
            raise ArchiveError(f"Chưa có kho lưu trữ tại {self.path}. Chạy: python -m agentcontent index-archive")
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)

    def count(self):
        return self.db.execute("SELECT count(*) FROM articles").fetchone()[0]

    def search(self, query, limit=5):
        """Articles containing every query word first; then, if too few, the best partial (OR) matches.
        OR alone ranked unrelated articles sharing one short common word ("can", "mac") at the top."""
        found = {}
        for operator in ("AND", "OR"):
            rows = self.db.execute(
                "SELECT a.doc_id, a.title, a.body, a.source, a.category, a.path FROM "
                "(SELECT rowid, bm25(docs, 4.0, 1.0) AS score FROM docs WHERE docs MATCH ? ORDER BY score LIMIT ?) "
                "AS hit JOIN articles AS a ON a.rowid = hit.rowid ORDER BY hit.score",
                (match_query(query, operator), limit)).fetchall()
            for r in rows:
                found.setdefault(r[0], {"id": r[0], "title": r[1], "text": r[2], "source": r[3], "category": r[4],
                                        "path": r[5]})
            if len(found) >= limit:
                break
        return list(found.values())[:limit]

    def close(self):
        self.db.close()


def iter_parquet_rows(files, min_chars=300):
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise ArchiveError(f"Cần cài pyarrow để đọc corpus: {INSTALL_HINT}") from exc
    for file in files:
        parquet = pq.ParquetFile(file)
        names = set(parquet.schema_arrow.names)
        if "text" not in names:
            raise ArchiveError(f"{file} không có cột text")
        columns = [c for c in COLUMNS if c in names]
        for batch in parquet.iter_batches(batch_size=2000, columns=columns):
            for row in batch.to_pylist():
                if len((row.get("text") or "").strip()) >= min_chars:
                    yield row


def build_index(rows, db_path, limit):
    """Write up to `limit` rows into a fresh index at db_path. Returns the number of documents."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    temp = db_path.with_suffix(".building")
    temp.unlink(missing_ok=True)
    db = sqlite3.connect(str(temp))
    try:
        db.executescript(SCHEMA)
        count, batch = 0, []

        def flush():
            db.executemany("INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?)", batch)
            db.executemany("INSERT INTO docs(rowid, title, body) VALUES (?, ?, ?)",
                           [(item[0], fold(item[2]), fold(item[3])) for item in batch])
            batch.clear()

        for row in rows:
            if count >= limit:
                break
            title, body = split_title(row["text"])
            count += 1
            batch.append((count, row.get("id") or str(count), title, body, row.get("source") or "",
                          row.get("category") or "", row.get("source_path") or ""))
            if len(batch) >= 2000:
                flush()
        if batch:
            flush()
        db.execute("INSERT INTO docs(docs) VALUES ('optimize')")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('documents', ?)", (str(count),))
        db.commit()
    finally:
        db.close()
    os.replace(temp, db_path)
    return count


def local_parquet_files(source):
    path = Path(source)
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(path.rglob("*.parquet"))
    return []


def download_hf_files(dataset, max_files, cache_dir):
    """Download the first `max_files` cleaned corpus shards (about 46k articles, 60 MB each)."""
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")  # the Xet backend fails on some Windows setups
    try:
        from huggingface_hub import HfApi, hf_hub_download
    except ImportError as exc:
        raise ArchiveError(f"Cần cài huggingface_hub để tải corpus: {INSTALL_HINT}") from exc
    names = sorted(f for f in HfApi().list_repo_files(dataset, repo_type="dataset")
                   if f.startswith(HF_CLEAN_PREFIX) and f.endswith(".parquet"))
    if not names:
        raise ArchiveError(f"Không thấy tệp parquet trong {dataset}/{HF_CLEAN_PREFIX}")
    return [Path(hf_hub_download(dataset, name, repo_type="dataset", local_dir=cache_dir))
            for name in names[:max_files]]

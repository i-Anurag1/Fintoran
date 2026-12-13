"""Private user-scoped document ingestion & Hybrid BM25 + Vector RRF retrieval."""
from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import uuid
from datetime import datetime, timezone

# --- sqlite3 & Windows onnxruntime compatibility before importing chromadb ---
if sys.platform == "win32":  # pragma: no cover
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        pass

try:
    import sqlite3 as _system_sqlite3
    _needs_shim = tuple(int(p) for p in _system_sqlite3.sqlite_version.split(".")[:3]) < (3, 35, 0)
except Exception:
    _needs_shim = True

if _needs_shim:  # pragma: no cover
    try:
        __import__("pysqlite3")
        sys.modules["sqlite3"] = sys.modules["pysqlite3"]
    except ImportError:
        pass

from database import db
from security.input_validation import validate_filename, validate_upload_size

MAX_CHUNK = 900
OVERLAP_LINES = 2
PRIVATE_DOC_DIR = os.getenv(
    "PRIVATE_DOCUMENT_DIR",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "private_documents"),
)


def _client():
    import chromadb

    path = os.getenv(
        "CHROMA_DOCUMENTS_DIR",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "document_chroma"),
    )
    os.makedirs(path, exist_ok=True)
    return chromadb.PersistentClient(path=path)


def _extract(filename, data):
    ext = os.path.splitext(filename)[1].lower()
    if ext == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
        except ImportError as exc:
            raise ValueError("PDF support requires pypdf") from exc
    return [(1, data.decode("utf-8-sig", errors="replace"))]


def _chunks(text: str) -> list[str]:
    """Layout-preserving line-aware chunker that keeps statement/invoice lines intact."""
    raw_lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in str(text).splitlines()]
    lines = [ln for ln in raw_lines if ln]
    if not lines:
        return []

    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in lines:
        if len(line) > MAX_CHUNK:
            if cur:
                chunks.append("\n".join(cur))
                cur, cur_len = [], 0
            step = max(1, MAX_CHUNK - 150)
            chunks.extend(line[i : i + MAX_CHUNK] for i in range(0, len(line), step))
            continue

        add_len = len(line) + (1 if cur else 0)
        if cur and cur_len + add_len > MAX_CHUNK:
            chunks.append("\n".join(cur))
            cur = cur[-OVERLAP_LINES:] if OVERLAP_LINES else []
            cur_len = sum(len(x) + 1 for x in cur)
        cur.append(line)
        cur_len += len(line) + 1

    if cur:
        chunks.append("\n".join(cur))
    return chunks


def _sanitize_chunk(text: str) -> str:
    return (
        str(text)
        .replace("<system>", "[system]")
        .replace("</system>", "[/system]")
        .replace("<developer>", "[developer]")
        .replace("</developer>", "[/developer]")
        .replace("<assistant>", "[assistant]")
        .replace("</assistant>", "[/assistant]")
    )


def _private_path(user_id: int, document_id: str, filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    return os.path.join(PRIVATE_DOC_DIR, str(user_id), str(document_id) + ext)


def _legacy_private_path(document_id: str, filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    return os.path.join(PRIVATE_DOC_DIR, str(document_id) + ext)


def _resolve_existing_private_path(user_id: int, document_id: str, filename: str) -> str | None:
    scoped = _private_path(user_id, document_id, filename)
    if os.path.isfile(scoped):
        return scoped
    legacy = _legacy_private_path(document_id, filename)
    if os.path.isfile(legacy):
        return legacy
    return None


def extract_document_pages(user_id: int, document_id: str) -> list[tuple[int, str]]:
    """Read and extract pages from a user's stored private document."""
    docs = db.get_documents(user_id)
    target = next((d for d in docs if d["document_id"] == document_id), None)
    if not target:
        return []
    path = _resolve_existing_private_path(user_id, document_id, target["filename"])
    if not path:
        return []
    with open(path, "rb") as fh:
        data = fh.read()
    return _extract(target["filename"], data)


def ingest(user_id, filename, data, mime_type="text/plain"):
    filename = validate_filename(filename)
    validate_upload_size(data)
    digest = hashlib.sha256(data).hexdigest()
    existing = [d for d in db.get_documents(user_id) if d["content_hash"] == digest]
    if existing:
        return {"status": "duplicate", "document": existing[0]}

    document_id = uuid.uuid4().hex
    pages = _extract(filename, data)
    ids, chunks, metadatas = [], [], []
    retrieved_at = datetime.now(timezone.utc).isoformat()
    for page, text in pages:
        for idx, chunk in enumerate(_chunks(text)):
            ids.append(f"{document_id}:{page}:{idx}")
            chunks.append(chunk)
            metadatas.append(
                {
                    "user_id": str(user_id),
                    "document_id": document_id,
                    "filename": filename,
                    "page": page,
                    "chunk": idx,
                    "source": "user_upload",
                    "content_hash": digest,
                    "retrieved_at": retrieved_at,
                }
            )

    user_dir = os.path.join(PRIVATE_DOC_DIR, str(user_id))
    os.makedirs(user_dir, exist_ok=True)
    private_path = _private_path(user_id, document_id, filename)

    collection = _client().get_or_create_collection(
        name=f"user_{user_id}_documents", metadata={"hnsw:space": "cosine"}
    )
    wrote_file = False
    added_vectors = False
    try:
        with open(private_path, "wb") as fh:
            fh.write(data)
        wrote_file = True
        try:
            os.chmod(private_path, 0o600)
        except OSError:
            pass

        if chunks:
            collection.add(ids=ids, documents=chunks, metadatas=metadatas)
            added_vectors = True

        db.upsert_document(
            user_id,
            document_id,
            filename,
            digest,
            mime_type or "application/octet-stream",
            len(pages),
            len(chunks),
        )
        db.log_audit(user_id, "document_ingested", "document", document_id, {"filename": filename, "chunks": len(chunks)})
    except Exception:
        if added_vectors:
            try:
                collection.delete(where={"$and": [{"user_id": str(user_id)}, {"document_id": document_id}]})
            except Exception:
                pass
        if wrote_file and os.path.exists(private_path):
            try:
                os.remove(private_path)
            except OSError:
                pass
        raise

    return {
        "status": "success",
        "document": {
            "document_id": document_id,
            "filename": filename,
            "chunks": len(chunks),
            "retrieved_at": retrieved_at,
        },
    }


def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:\.[a-z0-9]+)?", str(text).lower())


def search(user_id, query, k=5, document_id=None, hybrid: bool = True):
    """Hybrid BM25 + Dense Vector retrieval merged via Reciprocal Rank Fusion (RRF)."""
    if not query or not str(query).strip():
        return []
    collection = _client().get_or_create_collection(
        name=f"user_{user_id}_documents", metadata={"hnsw:space": "cosine"}
    )
    total = collection.count()
    if total == 0:
        return []

    where = {"user_id": str(user_id)}
    if document_id:
        where = {"$and": [where, {"document_id": document_id}]}

    n_dense = min(max(k * 3, 10), total)
    dense_res = collection.query(
        query_texts=[query],
        n_results=n_dense,
        where=where,
        include=["documents", "metadatas", "distances"],
    )
    dense_ids = dense_res.get("ids", [[]])[0]
    dense_docs = dense_res.get("documents", [[]])[0]
    dense_metas = dense_res.get("metadatas", [[]])[0]
    dense_dists = dense_res.get("distances", [[]])[0]

    candidates: dict[str, dict] = {}
    rrf_scores: dict[str, float] = {}
    rrf_k = 60.0

    for rank, (cid, doc, meta, dist) in enumerate(zip(dense_ids, dense_docs, dense_metas, dense_dists), start=1):
        candidates[cid] = {"text": doc, "metadata": meta, "distance": float(dist)}
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)

    if hybrid and total <= 2500:
        try:
            from rank_bm25 import BM25Okapi

            all_items = collection.get(where=where, include=["documents", "metadatas"])
            all_ids = all_items.get("ids", [])
            all_docs = all_items.get("documents", [])
            all_metas = all_items.get("metadatas", [])
            q_tokens = _tokenize(query)
            if all_docs and q_tokens:
                corpus_tokens = [_tokenize(d) for d in all_docs]
                bm25 = BM25Okapi(corpus_tokens)
                scores = bm25.get_scores(q_tokens)
                ranked_bm25 = sorted(
                    zip(all_ids, all_docs, all_metas, scores),
                    key=lambda x: x[3],
                    reverse=True,
                )
                for rank, (cid, doc, meta, sc) in enumerate(ranked_bm25[: max(k * 3, 10)], start=1):
                    if sc <= 0:
                        continue
                    if cid not in candidates:
                        candidates[cid] = {"text": doc, "metadata": meta, "distance": 0.5}
                    rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
        except Exception:
            pass

    ordered_ids = sorted(candidates.keys(), key=lambda cid: rrf_scores.get(cid, 0.0), reverse=True)[: max(1, k)]
    return [
        {
            "text": _sanitize_chunk(candidates[cid]["text"]),
            "metadata": candidates[cid]["metadata"],
            "distance": candidates[cid]["distance"],
            "rrf_score": round(rrf_scores.get(cid, 0.0), 4),
            "citation": f"{candidates[cid]['metadata'].get('filename')} p.{candidates[cid]['metadata'].get('page')}",
        }
        for cid in ordered_ids
    ]


def delete(user_id, document_id):
    collection = _client().get_or_create_collection(
        name=f"user_{user_id}_documents", metadata={"hnsw:space": "cosine"}
    )
    collection.delete(where={"$and": [{"user_id": str(user_id)}, {"document_id": document_id}]})
    docs = db.get_documents(user_id)
    target = next((d for d in docs if d["document_id"] == document_id), None)
    if target:
        for path in (
            _private_path(user_id, document_id, target["filename"]),
            _legacy_private_path(document_id, target["filename"]),
        ):
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
    return db.delete_document_record(user_id, document_id)


def reindex(user_id, document_id):
    """Rebuild one user's document vectors from its private source bytes."""
    docs = db.get_documents(user_id)
    target = next((d for d in docs if d["document_id"] == document_id), None)
    if not target:
        return {"status": "error", "message": "Document not found."}

    path = _resolve_existing_private_path(user_id, document_id, target["filename"])
    if not path:
        return {
            "status": "error",
            "message": "Original private document bytes are unavailable. Upload the document again to re-index it.",
        }

    try:
        with open(path, "rb") as fh:
            data = fh.read()
        digest = hashlib.sha256(data).hexdigest()
        if digest != target["content_hash"]:
            return {"status": "error", "message": "Private source integrity check failed. Re-upload the document."}

        collection = _client().get_or_create_collection(
            name=f"user_{user_id}_documents", metadata={"hnsw:space": "cosine"}
        )
        collection.delete(where={"$and": [{"user_id": str(user_id)}, {"document_id": document_id}]})

        pages = _extract(target["filename"], data)
        ids, chunks, metadatas = [], [], []
        retrieved_at = datetime.now(timezone.utc).isoformat()
        for page, text in pages:
            for idx, chunk in enumerate(_chunks(text)):
                ids.append(f"{document_id}:{page}:{idx}")
                chunks.append(chunk)
                metadatas.append(
                    {
                        "user_id": str(user_id),
                        "document_id": document_id,
                        "filename": target["filename"],
                        "page": page,
                        "chunk": idx,
                        "source": "user_upload",
                        "content_hash": digest,
                        "retrieved_at": retrieved_at,
                    }
                )
        if chunks:
            collection.add(ids=ids, documents=chunks, metadatas=metadatas)
        db.upsert_document(
            user_id,
            document_id,
            target["filename"],
            digest,
            target.get("mime_type") or "application/octet-stream",
            len(pages),
            len(chunks),
        )
        return {
            "status": "success",
            "message": f"Re-indexed {target['filename']} ({len(chunks)} chunks).",
            "document_id": document_id,
            "chunks": len(chunks),
            "retrieved_at": retrieved_at,
        }
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    except Exception:
        return {"status": "error", "message": "Document re-indexing is unavailable right now."}


def reset_user_documents(user_id):
    docs = db.get_documents(user_id)
    for document in docs:
        delete(user_id, document["document_id"])
    user_dir = os.path.join(PRIVATE_DOC_DIR, str(user_id))
    if os.path.isdir(user_dir):
        for name in os.listdir(user_dir):
            path = os.path.join(user_dir, name)
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass

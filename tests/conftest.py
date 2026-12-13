import os
import sys

# On Windows, preload onnxruntime before pandas/numpy so Chroma tests don't hit DLL conflicts
if sys.platform == "win32":
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        pass

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(autouse=True)
def _reset_caches():
    from providers.cache import provider_cache, query_cache

    provider_cache.clear()
    query_cache.clear()


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    """Points the db module at a fresh SQLite file for this test only."""
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("DB_PATH", str(db_path))

    from database import db as db_module

    monkeypatch.setattr(db_module, "DB_PATH", str(db_path))
    db_module.init_db()
    return db_module


@pytest.fixture()
def temp_chroma_dir(monkeypatch, tmp_path):
    """Points vector_memory at a fresh Chroma persist dir for this test only."""
    chroma_dir = tmp_path / "chroma_db"
    monkeypatch.setenv("CHROMA_PERSIST_DIR", str(chroma_dir))

    import memory.vector_memory as vm

    monkeypatch.setattr(vm, "PERSIST_DIR", str(chroma_dir))
    monkeypatch.setattr(vm, "_client", None)
    return vm


@pytest.fixture()
def temp_rag_dir(monkeypatch, tmp_path, temp_db):
    """Points rag.document_store at isolated temp storage and temp_db."""
    doc_chroma = tmp_path / "document_chroma"
    priv_docs = tmp_path / "private_documents"
    monkeypatch.setenv("CHROMA_DOCUMENTS_DIR", str(doc_chroma))
    monkeypatch.setenv("PRIVATE_DOCUMENT_DIR", str(priv_docs))

    import rag.document_store as ds

    monkeypatch.setattr(ds, "PRIVATE_DOC_DIR", str(priv_docs))
    return ds


@pytest.fixture()
def sample_user(temp_db):
    from auth import auth

    result = auth.signup("alice", "correcthorsebattery")
    assert result["success"]
    return result["user"]

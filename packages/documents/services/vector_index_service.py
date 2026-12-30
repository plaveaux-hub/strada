"""
vector_index_service.py — AI-03: Dynamic glossary and DC retrieval (RAG).

Replaces static full-glossary injection with top-K relevant term retrieval
per passage, based on semantic similarity.

Backend strategy:
  1. pgvector (if pgvector package + PostgreSQL extension available) — best quality, no extra store
  2. ChromaDB (if installed) — persistent SQLite, good quality
  3. TF-IDF (scipy/sklearn)  — zero extra deps, good enough for small corpora
  4. Keyword overlap         — pure Python fallback, always available

Interface: VectorBackend protocol — backend is selected automatically at runtime.

Public API:
    build_glossary_index(db, project_id, lang) -> VectorIndex
    build_dc_index(db, project_id)             -> VectorIndex
    retrieve_relevant_terms(index, text, k)    -> list[dict]
    retrieve_relevant_dcs(index, text, k)      -> list[dict]

Index management (used by rag_index_service for re-indexation):
    collect_glossary_documents / collect_dc_documents -> what a build would index
    active_persistent_backend() -> "pgvector" | "chroma" | None
    inspect_store(project_id, index_type)              -> physical state (count, dim)
    drop_store(project_id, index_type)                 -> delete a persistent store

Embeddings are produced by packages.settings.services.embedding_service (shared,
cached encoder; model-specific max_seq_length and prefixes).
"""

import logging
import math
import os
import re
from typing import Protocol, runtime_checkable
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.rag")

# ── VectorBackend protocol ────────────────────────────────────────────────────

@runtime_checkable
class VectorBackend(Protocol):
    """Minimal interface for a vector similarity backend."""

    def add(self, ids: list[str], documents: list[str], metadatas: list[dict]) -> None:
        """Index documents with their metadata."""
        ...

    def query(self, query_text: str, n_results: int) -> list[dict]:
        """
        Return top-n_results most similar documents.
        Each result: {id, document, metadata, score}
        """
        ...

    def count(self) -> int:
        """Number of indexed documents."""
        ...


# ── VectorIndex wrapper ───────────────────────────────────────────────────────

class VectorIndex:
    """
    Thin wrapper around a VectorBackend.
    Holds the backend + metadata about what was indexed.
    """

    def __init__(self, backend: VectorBackend, index_type: str, item_count: int):
        self._backend   = backend
        self.index_type = index_type   # "glossary" | "dc"
        self.item_count = item_count
        self.backend_name = type(backend).__name__

    def query(self, text: str, k: int) -> list[dict]:
        if self.item_count == 0:
            return []
        k = min(k, self.item_count)
        return self._backend.query(text, k)


# ── Backend implementations ───────────────────────────────────────────────────

class TFIDFBackend:
    """
    TF-IDF similarity backend using scipy sparse matrices.
    No external dependencies beyond what STRADA already uses.
    Falls back to pure Python if scipy not available.
    """

    def __init__(self):
        self._docs:      list[str]  = []
        self._metas:     list[dict] = []
        self._ids:       list[str]  = []
        self._matrix = None   # TF-IDF matrix (lazy build)
        self._vocab:  dict  = {}

    def add(self, ids, documents, metadatas):
        self._ids.extend(ids)
        self._docs.extend(documents)
        self._metas.extend(metadatas)
        self._matrix = None   # invalidate cache

    def _build_matrix(self):
        if self._matrix is not None:
            return
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            self._vectorizer = TfidfVectorizer(
                analyzer="word",
                ngram_range=(1, 2),
                min_df=1,
                sublinear_tf=True,
            )
            self._matrix = self._vectorizer.fit_transform(self._docs)
            self._use_sklearn = True
        except ImportError:
            # Pure Python TF-IDF fallback
            self._use_sklearn = False
            self._matrix = self._build_tfidf_pure()

    def _tokenize(self, text: str) -> list[str]:
        return re.findall(r"[a-z\u00e0-\u00ff]{2,}", text.lower())

    def _build_tfidf_pure(self) -> list[dict]:
        """Build TF-IDF vectors as dicts {token: weight}."""
        import math
        N = len(self._docs)
        # Doc frequency
        df: dict = {}
        tokenized = [self._tokenize(d) for d in self._docs]
        for toks in tokenized:
            for tok in set(toks):
                df[tok] = df.get(tok, 0) + 1
        # TF-IDF per doc
        vectors = []
        for toks in tokenized:
            tf: dict = {}
            for tok in toks:
                tf[tok] = tf.get(tok, 0) + 1
            vec = {}
            for tok, count in tf.items():
                idf = math.log((N + 1) / (df.get(tok, 0) + 1)) + 1
                vec[tok] = (count / len(toks)) * idf
            vectors.append(vec)
        return vectors

    def _cosine_pure(self, query_vec: dict, doc_vec: dict) -> float:
        dot  = sum(query_vec.get(t, 0) * w for t, w in doc_vec.items())
        qn   = math.sqrt(sum(v*v for v in query_vec.values())) or 1.0
        dn   = math.sqrt(sum(v*v for v in doc_vec.values())) or 1.0
        return dot / (qn * dn)

    def query(self, query_text: str, n_results: int) -> list[dict]:
        if not self._docs:
            return []
        self._build_matrix()

        if self._use_sklearn:
            from sklearn.metrics.pairwise import cosine_similarity
            q_vec = self._vectorizer.transform([query_text])
            sims  = cosine_similarity(q_vec, self._matrix).flatten()
            top_k = sims.argsort()[::-1][:n_results]
            return [
                {
                    "id":       self._ids[i],
                    "document": self._docs[i],
                    "metadata": self._metas[i],
                    "score":    float(sims[i]),
                }
                for i in top_k
            ]
        else:
            # Pure Python fallback
            query_vec = {}
            for tok in self._tokenize(query_text):
                query_vec[tok] = query_vec.get(tok, 0) + 1
            scores = [
                (i, self._cosine_pure(query_vec, dv))
                for i, dv in enumerate(self._matrix)
            ]
            scores.sort(key=lambda x: x[1], reverse=True)
            return [
                {
                    "id":       self._ids[i],
                    "document": self._docs[i],
                    "metadata": self._metas[i],
                    "score":    s,
                }
                for i, s in scores[:n_results]
            ]

    def count(self) -> int:
        return len(self._docs)


class KeywordBackend:
    """
    Pure Python keyword overlap backend.
    Zero dependencies. Used as last-resort fallback.
    Scoring: Jaccard similarity on word sets.
    """

    def __init__(self):
        self._docs:  list[str]  = []
        self._metas: list[dict] = []
        self._ids:   list[str]  = []

    def add(self, ids, documents, metadatas):
        self._ids.extend(ids)
        self._docs.extend(documents)
        self._metas.extend(metadatas)

    def _tok(self, text: str) -> set:
        return set(re.findall(r"[a-z\u00e0-\u00ff]{3,}", text.lower()))

    def query(self, query_text: str, n_results: int) -> list[dict]:
        q_toks = self._tok(query_text)
        if not q_toks:
            return []
        scores = []
        for i, doc in enumerate(self._docs):
            d_toks = self._tok(doc)
            inter  = len(q_toks & d_toks)
            union  = len(q_toks | d_toks) or 1
            scores.append((i, inter / union))
        scores.sort(key=lambda x: x[1], reverse=True)
        return [
            {
                "id":       self._ids[i],
                "document": self._docs[i],
                "metadata": self._metas[i],
                "score":    s,
            }
            for i, s in scores[:n_results]
            if s > 0
        ]

    def count(self) -> int:
        return len(self._docs)


def _resolve_model_id_for(project_id: int) -> str:
    """Embedding model a project's indexes must use: its pin, else the global default."""
    if project_id:
        try:
            from packages.settings.services.model_pin_service import effective_embedding_model
            return effective_embedding_model(int(project_id))
        except Exception as _exc:
            logging.getLogger(__name__).debug("ignored: %s", _exc)
    return _resolve_active_model_id()


def _resolve_active_model_id() -> str:
    """
    Global default embedding model id from AppSetting ``rag.embedding_model``
    (used for projects that are not pinned yet).

    Falls back to the catalogue default when the setting is absent or the
    database is unreachable, so backends never fail at construction because of it.
    """
    from packages.settings.services.embedding_service import (
        DEFAULT_MODEL_ID as _DEFAULT_EMB,
        SETTING_KEY      as _EMB_KEY,
    )
    try:
        from core.database import SessionLocal as _SL
        from packages.settings.services.settings_service import get_setting as _gs
        _db = _SL()
        try:
            return _gs(_db, tenant_id="default", key=_EMB_KEY, default=_DEFAULT_EMB)
        finally:
            _db.close()
    except Exception:
        return _DEFAULT_EMB


_INDEX_TYPE_RE = re.compile(r"^[a-z_]+$")
_PG_VISIBILITY_WARNED = False   # log the invisible-extension condition once per process


def _make_backend(project_id: int = 0, index_type: str = "default") -> VectorBackend:
    """
    Select the best available backend at runtime.
    Priority: pgvector > ChromaDB (persistent) > sklearn TF-IDF > keyword overlap.

    project_id and index_type are forwarded to backends so each
    project/index combination gets its own isolated store.
    """
    # 1. Try pgvector (DB-02) — requires pgvector Python package + PG extension
    try:
        backend = _PgVectorBackend(project_id=project_id, index_type=index_type)
        logger.debug("RAG backend: pgvector (project=%d, type=%s)", project_id, index_type)
        return backend
    except Exception as _pgv_exc:
        logger.debug("RAG backend: pgvector unavailable (%s) — falling through", _pgv_exc)

    # 2. Try ChromaDB
    try:
        import chromadb  # type: ignore
        logger.debug("RAG backend: ChromaDB %s (persistent)", chromadb.__version__)
        return _ChromaBackend(project_id=project_id, index_type=index_type)
    except ImportError:
        pass

    # 3. Try sklearn
    try:
        import sklearn  # type: ignore  # noqa: F401
        logger.debug("RAG backend: sklearn TF-IDF")
        return TFIDFBackend()
    except ImportError:
        pass

    logger.debug("RAG backend: keyword overlap (fallback)")
    return KeywordBackend()


class _PgVectorBackend:
    """
    DB-02: pgvector backend — stores embeddings in PostgreSQL using the vector extension.

    Each (project_id, index_type) pair gets its own table:
        strada_rag_glossary_<project_id>
        strada_rag_dc_<project_id>

    Tables are created on first use (idempotent CREATE TABLE IF NOT EXISTS).
    The column type is ``vector(<dim>)`` and is fixed at creation: switching to a
    model with another dimension requires dropping the table first
    (see ``drop_store`` / ``rag_index_service.prepare_store``).
    Embeddings come from the shared encoder cache in ``embedding_service``.
    Similarity search uses cosine distance (<=> operator).

    Raises on __init__ if:
      - pgvector Python package not installed
      - PostgreSQL vector extension not enabled
      - DB connection not available
    This allows _make_backend() to fall through to ChromaDB gracefully.
    """

    @classmethod
    def probe(cls) -> None:
        """Raise unless pgvector is usable (package, connection, PG extension)."""
        # Will raise ImportError if pgvector not installed — caught by _make_backend
        import pgvector.psycopg2  # type: ignore  # noqa: F401
        from pgvector.sqlalchemy import Vector  # type: ignore  # noqa: F401
        from sqlalchemy import text
        from core.database import engine as _engine

        with _engine.connect() as conn:
            result = conn.execute(text(
                "SELECT 1 FROM pg_extension WHERE extname = 'vector'"
            )).fetchone()
            if result is None:
                raise RuntimeError(
                    "pgvector extension not found in PostgreSQL — "
                    "run: CREATE EXTENSION IF NOT EXISTS vector;"
                )
            # The extension can exist yet be invisible: STRADA pins search_path to its own
            # schema, so a `vector` type created in `public` cannot be resolved and every
            # CREATE TABLE ... vector(N) fails. Detect that here instead of at the first
            # add(), where it used to degrade the corpus run to keyword matching unnoticed.
            try:
                conn.execute(text("SELECT CAST(NULL AS vector(3))"))
            except Exception as exc:
                global _PG_VISIBILITY_WARNED
                if not _PG_VISIBILITY_WARNED:
                    _PG_VISIBILITY_WARNED = True
                    logger.warning(
                        "pgvector is installed but its 'vector' type is not on STRADA's "
                        "search_path, so the pgvector backend is disabled. Fix with: "
                        "ALTER EXTENSION vector SET SCHEMA <STRADA_DB_SCHEMA>;  (%s)",
                        str(exc).splitlines()[0],
                    )
                raise RuntimeError("pgvector 'vector' type not visible on the search_path") from exc

    @staticmethod
    def table_name_for(project_id: int, index_type: str) -> str:
        if not _INDEX_TYPE_RE.match(index_type):
            raise ValueError(f"Invalid index type: {index_type!r}")
        return f"strada_rag_{index_type}_{int(project_id)}"

    def __init__(self, project_id: int = 0, index_type: str = "default"):
        self.probe()
        from pgvector.sqlalchemy import Vector  # type: ignore

        self._model_id    = _resolve_model_id_for(project_id)
        self._project_id  = project_id
        self._index_type  = index_type
        self._table_name  = self.table_name_for(project_id, index_type)
        self._Vector      = Vector
        self._dim: int    = 0   # resolved lazily on first add()
        self._engine      = self._get_engine()

    # ── Helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _get_engine():
        from core.database import engine as _engine
        return _engine

    def _embed(self, texts: list[str]) -> list[list[float]]:
        """Embed documents to be stored (shared, cached encoder)."""
        from packages.settings.services.embedding_service import encode_documents
        return encode_documents(self._model_id, texts)

    def _embed_query(self, text_: str) -> list[float]:
        """Embed a single query string (applies the model's query prefix)."""
        from packages.settings.services.embedding_service import encode_queries
        return encode_queries(self._model_id, [text_])[0]

    def _ensure_table(self, dim: int):
        """Create the embedding table if it does not exist."""
        from sqlalchemy import text
        with self._engine.begin() as conn:
            conn.execute(text(f"""
                CREATE TABLE IF NOT EXISTS {self._table_name} (
                    id          TEXT PRIMARY KEY,
                    document    TEXT NOT NULL,
                    metadata    JSONB,
                    embedding   vector({dim})
                )
            """))
        # HNSW needs no training data. The former ivfflat index was created on an empty table
        # (its centroids are fit at build time), and with the default probes=1 it could return
        # fewer rows than requested — or none — on small corpora. ivfflat remains the fallback
        # for pgvector < 0.5, which has no HNSW.
        idx = f"idx_{self._table_name}_emb"
        try:
            with self._engine.begin() as conn:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {idx} ON {self._table_name} "
                    f"USING hnsw (embedding vector_cosine_ops)"
                ))
        except Exception:
            logger.info("pgvector HNSW unavailable; falling back to ivfflat for %s", self._table_name)
            with self._engine.begin() as conn:
                conn.execute(text(
                    f"CREATE INDEX IF NOT EXISTS {idx} ON {self._table_name} "
                    f"USING ivfflat (embedding vector_cosine_ops) WITH (lists = 10)"
                ))

    # ── Store management (used by rag_index_service) ──────────────────────

    @classmethod
    def inspect(cls, project_id: int, index_type: str) -> dict:
        """Describe the physical store: {exists, count, dim}. Never loads a model."""
        from sqlalchemy import text
        from core.database import engine as _engine

        name = cls.table_name_for(project_id, index_type)
        with _engine.connect() as conn:
            reg = conn.execute(text("SELECT to_regclass(:t)"), {"t": name}).scalar()
            if reg is None:
                return {"exists": False, "count": 0, "dim": None}
            count = conn.execute(text(f"SELECT COUNT(*) FROM {name}")).scalar() or 0
            # For vector(N) columns, atttypmod holds N (works on empty tables too).
            dim = conn.execute(text(
                "SELECT atttypmod FROM pg_attribute "
                "WHERE attrelid = to_regclass(:t) AND attname = 'embedding'"
            ), {"t": name}).scalar()
        return {
            "exists": True,
            "count":  int(count),
            "dim":    int(dim) if dim and int(dim) > 0 else None,
        }

    @classmethod
    def drop(cls, project_id: int, index_type: str) -> None:
        """Drop the table so it can be recreated with another dimension."""
        from sqlalchemy import text
        from core.database import engine as _engine

        name = cls.table_name_for(project_id, index_type)
        with _engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {name}"))

    # ── VectorBackend protocol ────────────────────────────────────────────

    def add(self, ids: list, documents: list, metadatas: list) -> None:
        if not documents:
            return

        import json
        from sqlalchemy import text

        embeddings = self._embed(documents)
        dim = len(embeddings[0])

        if self._dim == 0:
            self._dim = dim
            self._ensure_table(dim)

        with self._engine.begin() as conn:
            for doc_id, doc, meta, emb in zip(ids, documents, metadatas, embeddings):
                conn.execute(text(f"""
                    INSERT INTO {self._table_name} (id, document, metadata, embedding)
                    VALUES (:id, :doc, CAST(:meta AS jsonb), CAST(:emb AS vector))
                    ON CONFLICT (id) DO UPDATE
                        SET document  = EXCLUDED.document,
                            metadata  = EXCLUDED.metadata,
                            embedding = EXCLUDED.embedding
                """), {
                    "id":   doc_id,
                    "doc":  doc,
                    "meta": json.dumps(meta),
                    "emb":  str(emb),
                })

    def keep_only(self, ids: list) -> int:
        """Delete the entries that are not in ``ids``. Returns how many."""
        from sqlalchemy import text
        with self._engine.begin() as conn:
            return conn.execute(text(f"DELETE FROM {self._table_name} WHERE NOT (id = ANY(:ids))"),
                                {"ids": list(ids)}).rowcount

    def query(self, query_text: str, n_results: int) -> list[dict]:
        if self.count() == 0:
            return []

        from sqlalchemy import text

        query_emb = self._embed_query(query_text)
        n_results = min(n_results, self.count())

        with self._engine.connect() as conn:
            rows = conn.execute(text(f"""
                SELECT id, document, metadata,
                       1 - (embedding <=> CAST(:emb AS vector)) AS score
                FROM   {self._table_name}
                ORDER  BY embedding <=> CAST(:emb AS vector)
                LIMIT  :k
            """), {"emb": str(query_emb), "k": n_results}).fetchall()

        return [
            {
                "id":       row[0],
                "document": row[1],
                "metadata": row[2] if isinstance(row[2], dict) else (safe_json_field(row[2], default={}) if row[2] else {}),
                "score":    float(row[3]),
            }
            for row in rows
        ]

    def count(self) -> int:
        from sqlalchemy import text
        try:
            with self._engine.connect() as conn:
                result = conn.execute(
                    text(f"SELECT COUNT(*) FROM {self._table_name}")
                ).scalar()
            return result or 0
        except Exception:
            return 0


class _ChromaBackend:
    """
    ChromaDB persistent backend — one SQLite store per project, per index type.

    P4 change: replaced chromadb.Client() (ephemeral, rebuilt every corpus run)
    with chromadb.PersistentClient(path=...) so the vector index accumulates
    across runs. Each project gets its own directory under db/chroma/:

        db/chroma/project_{project_id}/glossary/
        db/chroma/project_{project_id}/dc/

    The collection is upserted (add_or_update) so re-indexing on subsequent
    runs updates existing embeddings without duplicating them.

    Embeddings are computed by STRADA (shared encoder cache in embedding_service)
    and handed to Chroma explicitly; the collection carries NO embedding function.
    That keeps the model choice out of Chroma's persisted collection config, so
    changing the model can never trigger Chroma's embedding-function conflict check.

    Embedding model is read from AppSetting "rag.embedding_model" at
    instantiation. Defaults to paraphrase-multilingual-mpnet-base-v2.

    Fallback: if PersistentClient fails (permissions, disk full, corrupted
    store), the backend silently degrades to an ephemeral client so corpus
    runs never fail due to RAG storage issues.
    """

    # Base directory for all Chroma stores — sibling of strada.db
    _CHROMA_BASE: str = ""

    @classmethod
    def _base_dir(cls) -> str:
        if not cls._CHROMA_BASE:
            from core.database import DB_DIR
            cls._CHROMA_BASE = os.path.join(DB_DIR, "chroma")
        return cls._CHROMA_BASE

    @classmethod
    def store_path(cls, project_id: int, index_type: str) -> str:
        if not _INDEX_TYPE_RE.match(index_type):
            raise ValueError(f"Invalid index type: {index_type!r}")
        return os.path.join(cls._base_dir(), f"project_{int(project_id)}", index_type)

    _COLLECTION_META = {"hnsw:space": "cosine"}

    def __init__(self, project_id: int = 0, index_type: str = "default"):
        import chromadb  # type: ignore

        self._model_id   = _resolve_model_id_for(project_id)
        self._project_id = project_id
        self._index_type = index_type

        # Attempt persistent client; fall back to ephemeral on any error
        try:
            persist_path = self.store_path(project_id, index_type)
            os.makedirs(persist_path, exist_ok=True)
            self._client = chromadb.PersistentClient(path=persist_path)
            self._persistent = True
            logger.debug(
                "RAG ChromaDB: persistent store at %s (model=%s)", persist_path, self._model_id
            )
        except Exception as exc:
            logger.warning(
                "RAG ChromaDB: persistent client failed (%s) — falling back to ephemeral", exc
            )
            self._client = chromadb.Client()
            self._persistent = False

        self._col = self._open_collection()

    def _open_collection(self):
        """get_or_create so existing embeddings survive restart."""
        name = f"strada_{self._index_type}"
        try:
            return self._client.get_or_create_collection(
                name=name, metadata=dict(self._COLLECTION_META), embedding_function=None,
            )
        except Exception as exc:
            # Collections written by older STRADA versions persist an embedding-function
            # config that can conflict with ours. Vectors are derived data: recreate.
            logger.warning(
                "RAG ChromaDB: collection %s unusable (%s) — recreating it", name, exc
            )
            try:
                self._client.delete_collection(name)
            except Exception as _exc:
                logging.getLogger(__name__).debug("ignored: %s", _exc)
            return self._client.get_or_create_collection(
                name=name, metadata=dict(self._COLLECTION_META), embedding_function=None,
            )

    # ── Store management (used by rag_index_service) ──────────────────────

    @classmethod
    def inspect(cls, project_id: int, index_type: str) -> dict:
        """Describe the physical store: {exists, count, dim}. Never loads a model."""
        path = cls.store_path(project_id, index_type)
        if not os.path.isdir(path):
            return {"exists": False, "count": 0, "dim": None}
        import chromadb  # type: ignore

        client = chromadb.PersistentClient(path=path)
        try:
            col = client.get_collection(name=f"strada_{index_type}", embedding_function=None)
        except Exception:
            return {"exists": False, "count": 0, "dim": None}
        count = col.count()
        dim = None
        if count:
            got = col.get(limit=1, include=["embeddings"])
            embs = got.get("embeddings")
            if embs is not None and len(embs) > 0:
                dim = len(embs[0])
        return {"exists": True, "count": int(count), "dim": dim}

    @classmethod
    def drop(cls, project_id: int, index_type: str) -> None:
        """Delete the collection so it can be recreated with another dimension."""
        path = cls.store_path(project_id, index_type)
        if not os.path.isdir(path):
            return
        import chromadb  # type: ignore

        client = chromadb.PersistentClient(path=path)
        try:
            client.delete_collection(name=f"strada_{index_type}")
        except Exception as exc:
            if "does not exist" in str(exc).lower() or "not found" in str(exc).lower():
                return
            raise

    # ── VectorBackend protocol ────────────────────────────────────────────

    def add(self, ids, documents, metadatas):
        """Upsert documents — updates existing embeddings, adds new ones."""
        if not documents:
            return
        from packages.settings.services.embedding_service import encode_documents
        embeddings = encode_documents(self._model_id, list(documents))
        # upsert = add if new, update if id already exists
        self._col.upsert(
            ids=ids, documents=documents, embeddings=embeddings, metadatas=metadatas,
        )

    def keep_only(self, ids) -> int:
        """Delete the entries that are not in ``ids``. Returns how many."""
        stale = sorted(set(self._col.get(include=[])["ids"]) - set(ids))
        for i in range(0, len(stale), 1000):
            self._col.delete(ids=stale[i:i + 1000])
        return len(stale)

    def query(self, query_text: str, n_results: int) -> list[dict]:
        if self._col.count() == 0:
            return []
        from packages.settings.services.embedding_service import encode_queries
        n_results = min(n_results, self._col.count())
        res = self._col.query(
            query_embeddings=encode_queries(self._model_id, [query_text]),
            n_results=n_results,
        )
        results = []
        for i in range(len(res["ids"][0])):
            results.append({
                "id":       res["ids"][0][i],
                "document": res["documents"][0][i],
                "metadata": res["metadatas"][0][i],
                "score":    1 - res["distances"][0][i],  # cosine distance → similarity
            })
        return results

    def count(self) -> int:
        return self._col.count()


# ── Persistent-store helpers (backend-agnostic) ───────────────────────────────

def active_persistent_backend() -> "str | None":
    """
    Which persistent store ``build_*_index`` will use: "pgvector", "chroma" or None.

    None means the index lives in memory (TF-IDF / keyword) and is rebuilt on every
    corpus run, so there is nothing to re-index.
    """
    try:
        _PgVectorBackend.probe()
        return "pgvector"
    except Exception as _exc:
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    try:
        import chromadb  # type: ignore  # noqa: F401
        return "chroma"
    except ImportError:
        return None


def inspect_store(project_id: int, index_type: str) -> dict:
    """
    Physical state of the persistent store for one (project, index type).

    Returns {"backend": "pgvector"|"chroma"|None, "exists": bool, "count": int, "dim": int|None}.
    Never loads an embedding model.
    """
    kind = active_persistent_backend()
    if kind == "pgvector":
        info = _PgVectorBackend.inspect(project_id, index_type)
    elif kind == "chroma":
        info = _ChromaBackend.inspect(project_id, index_type)
    else:
        info = {"exists": False, "count": 0, "dim": None}
    return {"backend": kind, **info}


def drop_store(project_id: int, index_type: str) -> bool:
    """Delete the persistent store for one (project, index type). Returns True if a backend handled it."""
    kind = active_persistent_backend()
    if kind == "pgvector":
        _PgVectorBackend.drop(project_id, index_type)
    elif kind == "chroma":
        _ChromaBackend.drop(project_id, index_type)
    else:
        return False
    return True


# ── Public API ────────────────────────────────────────────────────────────────

def collect_glossary_documents(
    db,
    *,
    project_id: int,
    lang: str = "en",
    max_terms: int = 200,
) -> tuple[list, list, list]:
    """
    Collect the (ids, documents, metadatas) that ``build_glossary_index`` indexes.

    Pure data collection — no embedding, no backend. Shared with
    ``rag_index_service`` so recommendations are computed from exactly the same
    items that a build would index.

    Indexes: term + definition (combined text for better matching).
    Metadata stored per entry: {term, domain, term_type, definition, abbreviation}

    R-SEM-5: max_terms is configurable via AppSetting
    ``rag.glossary_index_max_terms`` (project-level key tried first,
    then global).  The ``max_terms`` parameter is used as fallback if the
    setting is absent, keeping backward compatibility.
    """
    # R-SEM-5: resolve limit from AppSettings (project-scoped if available)
    try:
        from core.models import get_setting as _gs
        _cfg = _gs(db, "rag.glossary_index_max_terms", str(max_terms))
        max_terms = int(_cfg)
    except Exception as _exc:
        logging.getLogger(__name__).debug("ignored: %s", _exc)  # fallback to parameter value
    ids, documents, metadatas = [], [], []

    try:
        from core.pipeline.signal_service import build_glossary_index as _build_gi
        # Reuse existing glossary collection builder
        gi = _build_gi(db, project_id=project_id, max_terms=max_terms)
        terms = gi.get(lang) or gi.get("en") or []

        for i, t in enumerate(terms):
            term_text = t.get("term", "")
            definition = t.get("definition", "")
            # Combined document for richer matching
            doc = f"{term_text}. {definition}".strip()
            if not doc or doc == ".":
                continue
            ids.append(f"term_{i}")
            documents.append(doc)
            metadatas.append({
                "term":         term_text,
                "domain":       t.get("domain", ""),
                "term_type":    t.get("term_type", ""),
                "definition":   definition,
                "abbreviation": t.get("abbreviation", "") or "",
            })

    except Exception as e:
        logger.warning("build_glossary_index: failed to load terms: %s", e)

    return ids, documents, metadatas


def collect_dc_documents(db, *, project_id: int) -> tuple[list, list, list]:
    """
    Collect the (ids, documents, metadatas) that ``build_dc_index`` indexes.

    Indexes: DC label + description (combined).
    Metadata: {id, label, desc}
    """
    ids, documents, metadatas = [], [], []

    try:
        from core.models import DOMNode, DOMActivation

        activations = (
            db.query(DOMActivation)
            .filter(
                DOMActivation.project_id == project_id,
                DOMActivation.active     == True,
            )
            .all()
        )
        active_ids = [a.dom_node_id for a in activations]

        if active_ids:
            nodes = (
                db.query(DOMNode)
                .filter(DOMNode.id.in_(active_ids))
                .all()
            )
            for node in nodes:
                label = node.label_en or node.id
                desc  = (node.definition_en or "")[:300]
                doc   = f"{label}. {desc}".strip()
                ids.append(node.id)
                documents.append(doc)
                metadatas.append({
                    "id":    node.id,
                    "label": label,
                    "desc":  desc,
                })

    except Exception as e:
        logger.warning("build_dc_index: failed to load DCs: %s", e)

    return ids, documents, metadatas


def _index_with_backend(
    project_id: int,
    index_type: str,
    ids: list,
    documents: list,
    metadatas: list,
) -> VectorIndex:
    """
    Shared tail of build_glossary_index / build_dc_index.

    1. ``prepare_store`` drops a persistent store whose vectors cannot coexist with
       the active model (different encoding or dimension), instead of letting
       ``backend.add`` fail and silently degrade the run to keyword matching.
    2. Indexes the documents.
    3. ``record_build`` stores the index fingerprint used by the re-index
       recommendation (see rag_index_service).

    Steps 1 and 3 never raise: they are bookkeeping around the build.
    """
    try:
        from packages.documents.services import rag_index_service as _ris
        _ris.prepare_store(project_id, index_type, source_count=len(ids))
    except Exception as e:
        logger.debug("rag_index prepare_store skipped: %s", e)

    backend = _make_backend(project_id=project_id, index_type=index_type)
    persisted = False
    if ids:
        try:
            backend.add(ids, documents, metadatas)
            persisted = isinstance(backend, (_PgVectorBackend, _ChromaBackend)) and getattr(backend, "_persistent", True)
        except Exception as e:
            logger.warning("build_%s_index: backend.add failed: %s", index_type, e)
            backend = KeywordBackend()
            backend.add(ids, documents, metadatas)

    if persisted:
        try:                              # an upsert never removes the terms or capabilities taken out of the project
            backend.keep_only(ids)
        except Exception as e:
            logger.warning("build_%s_index: old entries not removed: %s", index_type, e)
        try:
            from packages.documents.services import rag_index_service as _ris
            _ris.record_build(
                project_id, index_type, ids, documents,
                backend_name=type(backend).__name__,
            )
        except Exception as e:
            logger.debug("rag_index record_build skipped: %s", e)

    return VectorIndex(backend, index_type, len(ids))


def build_glossary_index(
    db,
    *,
    project_id: int,
    lang: str = "en",
    max_terms: int = 200,
) -> VectorIndex:
    """
    Build a vector index of glossary terms for a project.

    Called once per corpus run. Never raises — returns empty index on error.
    """
    ids, documents, metadatas = collect_glossary_documents(
        db, project_id=project_id, lang=lang, max_terms=max_terms,
    )
    idx = _index_with_backend(project_id, "glossary", ids, documents, metadatas)
    logger.debug(
        "build_glossary_index: %d terms indexed via %s (project=%d lang=%s)",
        len(ids), idx.backend_name, project_id, lang,
    )
    return idx


def build_dc_index(
    db,
    *,
    project_id: int,
) -> VectorIndex:
    """
    Build a vector index of active DC anchors for a project.

    Called once per corpus run. Never raises — returns empty index on error.
    """
    ids, documents, metadatas = collect_dc_documents(db, project_id=project_id)
    idx = _index_with_backend(project_id, "dc", ids, documents, metadatas)
    logger.debug(
        "build_dc_index: %d DCs indexed via %s (project=%d)",
        len(ids), idx.backend_name, project_id,
    )
    return idx


def retrieve_relevant_terms(
    index: VectorIndex | None,
    text: str,
    k: int = 15,
) -> list[dict]:
    """
    Retrieve the top-k glossary terms most relevant to the passage text.

    Returns list of term dicts compatible with the existing glossary_json format:
    [{term, domain, term_type, definition, abbreviation}, ...]

    Returns [] if index is None or empty — caller falls back to full glossary.
    """
    if index is None or index.item_count == 0 or not text.strip():
        return []

    try:
        results = index.query(text, k)
        terms = []
        for r in results:
            m = r["metadata"]
            entry = {
                "term":      m.get("term", ""),
                "domain":    m.get("domain", ""),
                "term_type": m.get("term_type", ""),
            }
            if m.get("definition"):
                entry["definition"] = m["definition"]
            if m.get("abbreviation"):
                entry["abbreviation"] = m["abbreviation"]
            terms.append(entry)
        return terms
    except Exception as e:
        logger.debug("retrieve_relevant_terms failed: %s", e)
        return []


def retrieve_relevant_terms_skos(
    index: VectorIndex | None,
    text: str,
    db=None,
    project_id: int = 0,
    k: int = 15,
) -> list[dict]:
    """
    R-SEM-1/2 — SKOS-expanded hybrid retrieval.

    Enhances the base retrieval with two strategies:

    1. **SKOS relation expansion (R-SEM-1)**
       For each top-k result, fetch its SKOS broader/narrower/related terms
       and inject them into a secondary query, then merge results using
       Reciprocal Rank Fusion (RRF).

    2. **Abbreviation expansion**
       Expand any known abbreviations in the passage text before querying,
       so "PII" matches entries whose canonical label is
       "Personally Identifiable Information".

    Falls back to plain `retrieve_relevant_terms` gracefully on any error.

    Parameters
    ----------
    index       : VectorIndex built from project glossary
    text        : passage text to query against
    db          : SQLAlchemy Session (optional — enables SKOS expansion)
    project_id  : used for SKOS relation queries
    k           : number of results to return
    """
    if index is None or index.item_count == 0 or not text.strip():
        return []

    # ── Step 1: expand abbreviations in query text ────────────────────────────
    expanded_text = _expand_abbreviations(text, index)

    # ── Step 2: base vector retrieval on expanded text ────────────────────────
    try:
        base_results = index.query(expanded_text, k)
    except Exception as e:
        logger.debug("skos_retrieval base query failed: %s", e)
        return retrieve_relevant_terms(index, text, k)

    if not base_results:
        return []

    # ── Step 3: SKOS relation expansion (requires DB + project_id) ───────────
    skos_results = []
    if db is not None and project_id:
        try:
            # Collect broader/narrower labels from top-5 results
            top_labels = [
                r["metadata"].get("term", "") for r in base_results[:5]
                if r["metadata"].get("term")
            ]
            related_labels = _fetch_skos_related_labels(db, top_labels, project_id)
            if related_labels:
                # Build a secondary query from related labels
                secondary_query = expanded_text + " " + " ".join(related_labels[:10])
                skos_results = index.query(secondary_query, k)
        except Exception as e:
            logger.debug("SKOS expansion failed (non-blocking): %s", e)

    # ── Step 4: Reciprocal Rank Fusion (R-SEM-2) ─────────────────────────────
    if skos_results:
        merged = _reciprocal_rank_fusion([base_results, skos_results], k=k)
    else:
        merged = base_results[:k]

    # ── Step 5: format output ─────────────────────────────────────────────────
    terms = []
    seen  = set()
    for r in merged:
        m    = r["metadata"]
        term = m.get("term", "")
        if not term or term in seen:
            continue
        seen.add(term)
        entry = {
            "term":      term,
            "domain":    m.get("domain", ""),
            "term_type": m.get("term_type", ""),
        }
        if m.get("definition"):
            entry["definition"] = m["definition"]
        if m.get("abbreviation"):
            entry["abbreviation"] = m["abbreviation"]
        terms.append(entry)

    return terms


def _expand_abbreviations(text: str, index: VectorIndex) -> str:
    """
    Replace known abbreviations in text with their full forms.

    For example: "PII data" → "PII Personally Identifiable Information data"

    Uses the abbreviation metadata stored in the index to build a lookup table
    on first call (cached in index.metadata).
    """
    try:
        if not hasattr(index, "_abbrev_map"):
            abbrev_map: dict[str, str] = {}
            # Build abbreviation → full term map from index metadata
            backend = index.backend
            if hasattr(backend, "_metadatas"):
                for m in backend._metadatas:
                    abbr = (m.get("abbreviation") or "").strip().upper()
                    term = m.get("term", "")
                    if abbr and term:
                        abbrev_map.setdefault(abbr, term)      # highest priority first
            index._abbrev_map = abbrev_map  # cache on index object

        abbrev_map = index._abbrev_map
        if not abbrev_map:
            return text

        words = text.split()
        expanded = []
        for w in words:
            upper = w.strip(".,;:()[]").upper()
            if upper in abbrev_map:
                expanded.append(w + " " + abbrev_map[upper])
            else:
                expanded.append(w)
        return " ".join(expanded)
    except Exception:
        return text


def _fetch_skos_related_labels(db, term_labels: list[str], project_id: int) -> list[str]:
    """
    Given a list of term labels, return their SKOS broader/narrower/related labels.

    Queries the GlossaryRelation table joining GlossaryTerm to get labels.
    Returns at most 15 related labels (deduped).
    """
    try:
        from core.models.glossary import GlossaryRelation
        from core.models import GlossaryTerm
        from packages.glossary.services.priority_service import project_terms

        # Resolve term labels → term IDs, in the vocabularies of the project
        in_project = project_terms(db, project_id)
        term_ids = [
            row.id
            for row in in_project.with_entities(GlossaryTerm.id)
            .filter(GlossaryTerm.term.in_(term_labels))
            .all()
        ]
        if not term_ids:
            return []

        # Fetch related IDs via SKOS relations
        rel_rows = (
            db.query(GlossaryRelation.target_term_id)
            .filter(
                GlossaryRelation.source_term_id.in_(term_ids),
                GlossaryRelation.relation_type.in_(["broader", "narrower", "related"]),
            )
            .distinct()
            .limit(20)
            .all()
        )
        object_ids = [r[0] for r in rel_rows if r[0] not in term_ids]
        if not object_ids:
            return []

        # Fetch labels of related terms
        labels = [
            row.term
            for row in in_project.with_entities(GlossaryTerm.term)
            .filter(GlossaryTerm.id.in_(object_ids))
            .limit(15)
            .all()
        ]
        return labels
    except Exception as e:
        logger.debug("_fetch_skos_related_labels: %s", e)
        return []


def _reciprocal_rank_fusion(
    result_lists: list[list[dict]],
    k: int = 15,
    rrf_k: int = 60,
) -> list[dict]:
    """
    Merge multiple ranked result lists using Reciprocal Rank Fusion.

    RRF score = sum(1 / (rrf_k + rank)) across all lists.
    Higher score = better combined rank.

    rrf_k=60 is the standard constant from the original RRF paper (Cormack 2009).
    """
    scores: dict[str, float]  = {}
    best_doc: dict[str, dict] = {}

    for result_list in result_lists:
        for rank, result in enumerate(result_list, start=1):
            doc_id = result.get("id", "") or result["metadata"].get("term", "")
            if not doc_id:
                continue
            scores[doc_id]   = scores.get(doc_id, 0.0) + 1.0 / (rrf_k + rank)
            best_doc[doc_id] = result  # keep the result dict for metadata access

    # Sort by descending RRF score
    ranked_ids = sorted(scores, key=lambda i: scores[i], reverse=True)
    return [best_doc[i] for i in ranked_ids[:k] if i in best_doc]


def retrieve_relevant_dcs(
    index: VectorIndex | None,
    text: str,
    k: int = 10,
) -> list[dict]:
    """
    Retrieve the top-k DC anchors most relevant to the passage text.

    Returns list of DC dicts compatible with available_dc format:
    [{id, label, desc}, ...]

    Returns [] if index is None or empty — caller uses full DC list.
    """
    if index is None or index.item_count == 0 or not text.strip():
        return []

    try:
        results = index.query(text, k)
        return [
            {
                "id":    r["metadata"].get("id", ""),
                "label": r["metadata"].get("label", ""),
                "desc":  r["metadata"].get("desc",  ""),
            }
            for r in results
        ]
    except Exception as e:
        logger.debug("retrieve_relevant_dcs failed: %s", e)
        return []

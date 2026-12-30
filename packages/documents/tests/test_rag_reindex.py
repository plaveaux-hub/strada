"""
Tests for RAG re-indexation — catalogue, fingerprints, recommendation rules, self-healing
builds and re-index jobs.

Layers
------
1. Pure logic (no I/O): catalogue integrity, content fingerprints, assess_index() rule
   matrix, decide_prepare().
2. Integration with a real vector store and a FAKE encoder (deterministic hashed
   bag-of-words with the catalogue's dimensions), so the full path — embed, upsert,
   inspect, drop, rebuild, assess — runs without downloading any model. Every test
   runs against:
     - ChromaDB in a temp directory (skipped when chromadb is not installed), and
     - pgvector, when STRADA_TEST_PG_URL points at a PostgreSQL database whose role
       may create schemas and the ``vector`` extension, e.g.
         STRADA_TEST_PG_URL=postgresql+psycopg2://postgres@localhost/strada_test
       The tests wipe that database's STRADA schema (``STRADA_DB_SCHEMA``, default
       ``strada``): never point them at real data.
"""

import hashlib
import os
import re
import time

import pytest

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

from packages.documents.services import rag_index_service as ris
from packages.settings.services import embedding_service as emb


# ═════════════════════════════════════════════════════════════════════════════
# 1. Pure logic
# ═════════════════════════════════════════════════════════════════════════════

class TestCatalogue:
    def test_ids_are_unique(self):
        ids = [m["id"] for m in emb.EMBEDDING_MODELS]
        assert len(ids) == len(set(ids))

    def test_default_model_is_in_catalogue(self):
        assert emb.get_model_spec(emb.DEFAULT_MODEL_ID) is not None

    def test_exactly_one_recommended_model(self):
        assert sum(1 for m in emb.EMBEDDING_MODELS if m["recommended"]) == 1

    def test_every_model_declares_a_positive_dimension(self):
        for m in emb.EMBEDDING_MODELS:
            assert isinstance(m["dim"], int) and m["dim"] > 0, m["id"]

    def test_known_dimensions(self):
        dims = {m["id"]: m["dim"] for m in emb.EMBEDDING_MODELS}
        assert dims["all-MiniLM-L6-v2"] == 384
        assert dims["paraphrase-multilingual-MiniLM-L12-v2"] == 384
        assert dims["paraphrase-multilingual-mpnet-base-v2"] == 768
        assert dims["BAAI/bge-m3"] == 1024

    def test_legacy_models_keep_the_library_default_sequence_length(self):
        # Changing these would silently alter the vectors of every project already pinned to them.
        got = {m: emb.get_model_spec(m)["max_seq_length"] for m in (
            "all-MiniLM-L6-v2", "paraphrase-multilingual-MiniLM-L12-v2",
            "paraphrase-multilingual-mpnet-base-v2")}
        assert got == {"all-MiniLM-L6-v2": 256, "paraphrase-multilingual-MiniLM-L12-v2": 128,
                       "paraphrase-multilingual-mpnet-base-v2": 128}

    def test_slugs_are_dom_safe_and_unique(self):
        slugs = [m["slug"] for m in emb.get_catalogue()]
        assert all(re.fullmatch(r"[A-Za-z0-9_]+", s) for s in slugs)
        assert len(slugs) == len(set(slugs))

    def test_catalogue_injects_status_and_error(self):
        for m in emb.get_catalogue():
            assert m["status"] in ("idle", "loading", "ready", "error")
            assert "error" in m

    def test_unknown_model_has_no_spec(self):
        assert emb.get_model_spec("nope/nope") is None


class TestEncodingSignature:
    def test_differs_between_models(self):
        sigs = {emb.encoding_signature(m["id"]) for m in emb.EMBEDDING_MODELS}
        assert len(sigs) == len(emb.EMBEDDING_MODELS)

    def test_models_with_the_same_dimension_still_differ(self):
        a = emb.encoding_signature("all-MiniLM-L6-v2")
        b = emb.encoding_signature("paraphrase-multilingual-MiniLM-L12-v2")
        assert a != b      # both 384-d: vectors are not interchangeable

    def test_is_stable(self):
        assert emb.encoding_signature("BAAI/bge-m3") == emb.encoding_signature("BAAI/bge-m3")

    def test_query_prefix_does_not_change_it(self, monkeypatch):
        before = emb.encoding_signature("Qwen/Qwen3-Embedding-0.6B")
        patched = [dict(m, query_prefix="something else") if m["id"] == "Qwen/Qwen3-Embedding-0.6B" else m
                   for m in emb.EMBEDDING_MODELS]
        monkeypatch.setattr(emb, "EMBEDDING_MODELS", patched)
        assert emb.encoding_signature("Qwen/Qwen3-Embedding-0.6B") == before

    def test_doc_prefix_and_rev_change_it(self, monkeypatch):
        before = emb.encoding_signature("BAAI/bge-m3")
        for field, value in (("doc_prefix", "passage: "), ("encoding_rev", 2)):
            patched = [dict(m, **{field: value}) if m["id"] == "BAAI/bge-m3" else m
                       for m in emb.EMBEDDING_MODELS]
            monkeypatch.setattr(emb, "EMBEDDING_MODELS", patched)
            assert emb.encoding_signature("BAAI/bge-m3") != before, field


class TestContentFingerprint:
    def test_order_independent(self):
        a = ris.content_fingerprint(["a", "b"], ["alpha", "beta"])
        b = ris.content_fingerprint(["b", "a"], ["beta", "alpha"])
        assert a["hash"] == b["hash"] and a["count"] == 2

    def test_detects_changed_text(self):
        a = ris.content_fingerprint(["a"], ["alpha"])
        b = ris.content_fingerprint(["a"], ["alpha!"])
        assert a["hash"] != b["hash"]

    def test_empty(self):
        fp = ris.content_fingerprint([], [])
        assert fp["count"] == 0 and fp["items"] == {}

    def test_items_dropped_for_huge_indexes(self):
        ids = [str(i) for i in range(ris.MAX_TRACKED_ITEMS + 1)]
        fp = ris.content_fingerprint(ids, ids)
        assert fp["items"] is None and fp["count"] == len(ids)


# ── assess_index rule matrix ──────────────────────────────────────────────────

MPNET = "paraphrase-multilingual-mpnet-base-v2"
MINI6 = "all-MiniLM-L6-v2"
MINI12 = "paraphrase-multilingual-MiniLM-L12-v2"
BGE = "BAAI/bge-m3"

ITEMS = {"t0": "aaaa1111", "t1": "bbbb2222", "t2": "cccc3333"}


def _src(items=None):
    items = dict(ITEMS if items is None else items)
    return {"count": len(items), "hash": ris.hashlib.sha256(
        "\n".join(f"{k}\x1f{v}" for k, v in sorted(items.items())).encode()).hexdigest()[:16],
        "items": items}


def _meta(model_id=MPNET, items=None, **fp_over):
    src = _src(items)
    fp = ris.current_fingerprint(model_id)
    fp.update(fp_over)
    return {"fingerprint": fp, "count": src["count"], "hash": src["hash"],
            "items": src["items"], "built_at": "2026-01-01T00:00:00+00:00"}


def _phys(count=3, dim=768, exists=True):
    return {"exists": exists, "count": count, "dim": dim}


def _assess(meta, physical, source=None, model=MPNET, backend="chroma"):
    return ris.assess_index(
        meta=meta, physical=physical, source=source or _src(),
        target_fp=ris.current_fingerprint(model), backend_kind=backend,
    )


class TestAssessIndex:
    def test_in_memory_backend_needs_nothing(self):
        r = _assess(None, _phys(exists=False, count=0), backend=None)
        assert (r["level"], r["reason"]) == ("not_needed", "in_memory_backend")

    def test_nothing_to_index_and_nothing_stored(self):
        r = _assess(None, _phys(exists=False, count=0), source=_src({}))
        assert (r["level"], r["reason"]) == ("not_needed", "no_source_items")

    def test_never_built_is_optional(self):
        r = _assess(None, _phys(exists=False, count=0))
        assert (r["level"], r["reason"]) == ("optional", "never_built")

    def test_store_emptied_after_build_is_optional(self):
        r = _assess(_meta(), _phys(exists=True, count=0))
        assert (r["level"], r["reason"]) == ("optional", "store_missing")

    def test_everything_removed_but_vectors_remain_is_recommended(self):
        r = _assess(_meta(), _phys(count=3), source=_src({}))
        assert (r["level"], r["reason"]) == ("recommended", "stale_entries")

    def test_up_to_date(self):
        r = _assess(_meta(), _phys())
        assert (r["level"], r["reason"]) == ("not_needed", "up_to_date")

    def test_legacy_index_with_other_dimension_is_mandatory(self):
        r = _assess(None, _phys(dim=384))
        assert (r["level"], r["reason"]) == ("mandatory", "legacy_dimension_mismatch")

    def test_legacy_index_with_same_dimension_is_recommended(self):
        r = _assess(None, _phys(dim=768))
        assert (r["level"], r["reason"]) == ("recommended", "legacy_unverified")

    def test_other_model_is_mandatory_even_with_the_same_dimension(self):
        # MiniLM-L6 and MiniLM-L12 are both 384-d but live in different spaces.
        r = _assess(_meta(MINI6), _phys(dim=384), model=MINI12)
        assert (r["level"], r["reason"]) == ("mandatory", "model_changed")
        assert r["params"]["old"] == MINI6

    def test_other_dimension_is_mandatory(self):
        r = _assess(_meta(MPNET), _phys(), model=BGE)
        assert (r["level"], r["reason"]) == ("mandatory", "model_changed")

    def test_same_model_new_encoding_is_mandatory(self):
        r = _assess(_meta(MPNET, encoding_sig="deadbeef"), _phys())
        assert (r["level"], r["reason"]) == ("mandatory", "encoding_changed")

    def test_physical_dimension_disagreeing_with_fingerprint_is_mandatory(self):
        r = _assess(_meta(MPNET), _phys(dim=384))
        assert (r["level"], r["reason"]) == ("mandatory", "dimension_mismatch")

    def test_schema_bump_is_recommended(self):
        r = _assess(_meta(MPNET, schema=0), _phys())
        assert (r["level"], r["reason"]) == ("recommended", "schema_changed")

    def test_removed_items_are_recommended(self):
        meta = _meta(items=ITEMS)
        current = {k: v for k, v in ITEMS.items() if k != "t2"}
        r = _assess(meta, _phys(count=3), source=_src(current))
        assert (r["level"], r["reason"]) == ("recommended", "stale_entries")
        assert r["params"]["n"] == 1

    def test_orphan_vectors_with_unchanged_content_are_recommended(self):
        r = _assess(_meta(), _phys(count=5))
        assert (r["level"], r["reason"]) == ("recommended", "stale_entries")
        assert r["params"]["n"] == 2

    def test_added_or_edited_items_are_optional(self):
        meta = _meta(items=ITEMS)
        current = dict(ITEMS, t3="dddd4444", t1="zzzz9999")
        r = _assess(meta, _phys(count=3), source=_src(current))
        assert (r["level"], r["reason"]) == ("optional", "content_changed")
        assert r["params"]["n"] == 2

    def test_seq_length_change_alone_is_optional(self):
        r = _assess(_meta(MPNET, max_seq_length=64), _phys())
        assert (r["level"], r["reason"]) == ("optional", "seq_length_changed")

    def test_without_per_item_hashes_a_shrunk_index_is_still_flagged(self):
        meta = _meta(items=ITEMS)
        meta["items"] = None
        r = _assess(meta, _phys(count=3), source=_src({"t0": "aaaa1111"}) | {"items": None})
        assert (r["level"], r["reason"]) == ("recommended", "stale_entries")


class TestLevelHelpers:
    def test_worst_level(self):
        assert ris.worst_level([]) == "not_needed"
        assert ris.worst_level(["optional", "mandatory", "recommended"]) == "mandatory"
        assert ris.worst_level(["optional", "not_needed"]) == "optional"

    def test_select_projects(self):
        assessment = {"projects": [
            {"project_id": 1, "level": "mandatory"},
            {"project_id": 2, "level": "recommended"},
            {"project_id": 3, "level": "optional"},
            {"project_id": 4, "level": "not_needed"},
        ]}
        assert ris.select_projects(assessment, "required") == [1]
        assert ris.select_projects(assessment, "recommended") == [1, 2]
        assert ris.select_projects(assessment, "all") == [1, 2, 3, 4]
        assert ris.select_projects(assessment, "ids", [4, 2, 99]) == [2, 4]
        with pytest.raises(ValueError):
            ris.select_projects(assessment, "nonsense")


class TestDecidePrepare:
    FP = {"encoding_sig": "S1", "dim": 768}

    def _meta(self, sig="S1"):
        return {"fingerprint": {"encoding_sig": sig}}

    def test_no_store_no_meta(self):
        assert ris.decide_prepare(None, {"exists": False}, self.FP, 5) is None

    def test_orphaned_meta_is_cleared(self):
        assert ris.decide_prepare(self._meta(), {"exists": False}, self.FP, 5) == "stale_meta"

    def test_empty_source_resets_the_store(self):
        assert ris.decide_prepare(self._meta(), {"exists": True, "dim": 768}, self.FP, 0) == "source_empty"

    def test_other_encoding_resets_the_store(self):
        assert ris.decide_prepare(self._meta("S0"), {"exists": True, "dim": 768}, self.FP, 5) == "encoding_changed"

    def test_legacy_store_with_other_dimension_is_reset(self):
        assert ris.decide_prepare(None, {"exists": True, "dim": 384}, self.FP, 5) == "dimension_mismatch"

    def test_compatible_store_is_kept(self):
        assert ris.decide_prepare(self._meta(), {"exists": True, "dim": 768}, self.FP, 5) is None

    def test_legacy_store_with_same_dimension_is_kept(self):
        assert ris.decide_prepare(None, {"exists": True, "dim": 768}, self.FP, 5) is None


# ═════════════════════════════════════════════════════════════════════════════
# 2. Integration: real ChromaDB + fake encoder
# ═════════════════════════════════════════════════════════════════════════════

class FakeEncoder:
    """Deterministic hashed bag-of-words: similar texts get similar vectors."""

    def __init__(self, dim: int):
        self.dim = dim

    def encode(self, texts, convert_to_numpy=True, show_progress_bar=False):
        import numpy as np
        out = np.zeros((len(texts), self.dim), dtype="float32")
        for i, text in enumerate(texts):
            for tok in re.findall(r"[a-z]+", text.lower()):
                out[i, int(hashlib.md5(tok.encode()).hexdigest(), 16) % self.dim] += 1.0
            if not out[i].any():
                out[i, 0] = 1.0
        return out

    def get_sentence_embedding_dimension(self):
        return self.dim


GLOSSARY = {
    "term_0": "Data Steward. Person responsible for data quality and governance of a data asset.",
    "term_1": "Data Owner. Business owner accountable for a data domain.",
    "term_2": "Predictive Model. Machine learning algorithm that forecasts future outcomes.",
}
DCS = {
    "DC-DQ":  "Data Quality. Manages data quality rules and stewardship.",
    "DC-MDM": "Master Data Management. Manages master data domains.",
}


PG_URL = os.environ.get("STRADA_TEST_PG_URL", "")


@pytest.fixture(params=["chroma", "pgvector"])
def env(request, tmp_path, monkeypatch):
    """Database behind the StorageProvider singleton, a real vector store, fake encoder."""
    from sqlalchemy import text
    from core.models import Base, Project
    from packages.core.database import provider as _provider
    from packages.documents.services import vector_index_service as vis

    kind = request.param
    if kind == "chroma":
        pytest.importorskip("chromadb")
        db_url = "sqlite:///:memory:"
    else:
        if not PG_URL:
            pytest.skip("set STRADA_TEST_PG_URL to run the pgvector tests")
        pytest.importorskip("pgvector")
        db_url = PG_URL

    _provider.reset_storage()
    if kind == "pgvector":
        # Clean slate. STRADA keeps its tables (and the strada_rag_* stores) in its own
        # schema, so wipe that one — STRADA_DB_SCHEMA, default "strada" — and make sure
        # the vector extension exists. A plain engine: no STRADA connect hooks involved.
        from sqlalchemy import create_engine
        schema = os.environ.get("STRADA_DB_SCHEMA", "strada")
        wipe = create_engine(db_url)
        try:
            with wipe.begin() as conn:
                conn.execute(text("DROP EXTENSION IF EXISTS vector CASCADE"))
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                conn.execute(text(f'CREATE SCHEMA "{schema}"'))
                # STRADA pins search_path to its schema, so the extension must live there.
                conn.execute(text(f'CREATE EXTENSION vector SCHEMA "{schema}"'))
        finally:
            wipe.dispose()
    storage = _provider.StorageProvider(db_url=db_url)
    storage.init_schema(Base)
    _provider._storage = storage

    if kind == "chroma":
        monkeypatch.setattr(vis._ChromaBackend, "_CHROMA_BASE", str(tmp_path / "chroma"))
        # Force the persistent Chroma path regardless of what is installed in the environment.
        monkeypatch.setattr(vis, "active_persistent_backend", lambda: "chroma")
        monkeypatch.setattr(vis._PgVectorBackend, "probe",
                            classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("no pg"))))
        backend_cls, backend_name = vis._ChromaBackend, "_ChromaBackend"
    else:
        assert vis.active_persistent_backend() == "pgvector", "pgvector probe failed on STRADA_TEST_PG_URL"
        backend_cls, backend_name = vis._PgVectorBackend, "_PgVectorBackend"

    state = {"glossary": dict(GLOSSARY), "dc": dict(DCS)}

    def _collect_glossary(db, *, project_id, lang="en", max_terms=200):
        ids = list(state["glossary"])
        docs = [state["glossary"][i] for i in ids]
        return ids, docs, [{"term": d.split(".")[0], "domain": "", "term_type": "",
                            "definition": d, "abbreviation": ""} for d in docs]

    def _collect_dc(db, *, project_id):
        ids = list(state["dc"])
        docs = [state["dc"][i] for i in ids]
        return ids, docs, [{"id": i, "label": d.split(".")[0], "desc": d} for i, d in zip(ids, docs)]

    monkeypatch.setattr(vis, "collect_glossary_documents", _collect_glossary)
    monkeypatch.setattr(vis, "collect_dc_documents", _collect_dc)

    def _fake_load(model_id):
        dim = emb.get_model_spec(model_id)["dim"]
        emb._RUNTIME_DIMS[model_id] = dim
        return FakeEncoder(dim)

    monkeypatch.setattr(emb, "_load_encoder", _fake_load)
    emb._ENCODER_CACHE.clear()
    emb._RUNTIME_DIMS.clear()
    ris.reset_job_state_for_tests()

    db = storage._session_factory()
    project = Project(name="RAG test project")
    db.add(project)
    db.commit()

    class Env:
        pass
    e = Env()
    e.db, e.state, e.project_id, e.vis = db, state, project.id, vis
    e.kind, e.backend_cls, e.backend_name = kind, backend_cls, backend_name

    def activate(model_id):
        emb.set_active_model_id(db, model_id=model_id, warm_up=False)
    e.activate = activate
    e.stored = lambda t: vis.inspect_store(project.id, t)
    e.assess = lambda model=None: ris.assess_all(db, model)["projects"][0]
    e.build = lambda: (vis.build_glossary_index(db, project_id=project.id),
                       vis.build_dc_index(db, project_id=project.id))
    yield e

    db.close()
    emb._ENCODER_CACHE.clear()
    emb._RUNTIME_DIMS.clear()
    ris.reset_job_state_for_tests()
    _provider.reset_storage()


class TestPgVectorVisibility:
    def test_extension_outside_the_search_path_disables_the_backend_with_a_clear_signal(self, env, caplog):
        if env.kind != "pgvector":
            pytest.skip("pgvector only")
        from sqlalchemy import create_engine, text
        vis = env.vis
        schema = os.environ.get("STRADA_DB_SCHEMA", "strada")
        admin = create_engine(PG_URL)
        try:
            with admin.begin() as conn:     # move the type out of STRADA's schema
                conn.execute(text(f'ALTER EXTENSION vector SET SCHEMA public'))
            vis._PG_VISIBILITY_WARNED = False
            assert vis.active_persistent_backend() != "pgvector"
            assert "ALTER EXTENSION vector SET SCHEMA" in caplog.text
            with pytest.raises(RuntimeError, match="not visible"):
                vis._PgVectorBackend.probe()
        finally:
            with admin.begin() as conn:
                conn.execute(text(f'ALTER EXTENSION vector SET SCHEMA "{schema}"'))
            admin.dispose()
        assert vis.active_persistent_backend() == "pgvector"


class TestBuildAndAssess:
    def test_build_records_a_fingerprint_and_persists_vectors(self, env):
        env.activate(MPNET)
        gi, dci = env.build()
        assert gi.backend_name == env.backend_name and dci.backend_name == env.backend_name
        assert env.stored("glossary") == {"backend": env.kind, "exists": True, "count": 3, "dim": 768}
        assert env.stored("dc")["count"] == 2

        meta = ris.load_meta(env.db, env.project_id, "glossary")
        assert meta["fingerprint"]["model_id"] == MPNET
        assert meta["fingerprint"]["dim"] == 768
        assert meta["count"] == 3

    def test_retrieval_works_end_to_end_through_the_cached_encoder(self, env):
        from packages.documents.services.vector_index_service import retrieve_relevant_terms
        env.activate(MPNET)
        gi, _ = env.build()
        terms = [t["term"] for t in retrieve_relevant_terms(gi, "who is the data steward for quality", k=1)]
        assert terms == ["Data Steward"]

    def test_a_build_removes_what_left_the_project(self, env):
        """The terms of a vocabulary taken out of the project were still found by the next analyses."""
        from packages.documents.services.vector_index_service import retrieve_relevant_terms
        env.activate(MPNET)
        env.build()
        gone = next(i for i, d in env.state["glossary"].items() if d.startswith("Data Steward"))
        del env.state["glossary"][gone]
        env.state["dc"].popitem()
        gi, _ = env.build()
        assert env.stored("glossary")["count"] == 2 and env.stored("dc")["count"] == 1
        assert "Data Steward" not in [t["term"] for t in retrieve_relevant_terms(gi, "data steward", k=5)]
        assert env.assess()["level"] == "not_needed"

    def test_fresh_build_is_not_needed(self, env):
        env.activate(MPNET)
        env.build()
        row = env.assess()
        assert row["level"] == "not_needed"
        assert {i["reason"] for i in row["indexes"].values()} == {"up_to_date"}

    def test_never_built_is_optional(self, env):
        env.activate(MPNET)
        assert env.assess()["level"] == "optional"

    def test_candidate_model_preview_does_not_change_the_active_model(self, env):
        env.activate(MPNET)
        env.build()
        preview = ris.assess_all(env.db, BGE)
        assert preview["is_candidate"] is True
        assert preview["summary"]["level"] == "mandatory"
        assert preview["summary"]["counts"]["mandatory"] == 1
        assert preview["active_model_id"] == MPNET
        assert ris.assess_all(env.db)["summary"]["level"] == "not_needed"

    def test_unknown_candidate_is_rejected(self, env):
        with pytest.raises(ValueError):
            ris.assess_all(env.db, "nope/nope")

    def test_switching_model_makes_the_index_mandatory(self, env):
        env.activate(MINI6)
        env.build()
        env.activate(MPNET)
        row = env.assess()
        assert row["level"] == "mandatory"
        assert row["indexes"]["glossary"]["reason"] == "model_changed"
        assert row["indexes"]["glossary"]["indexed_model"] == MINI6

    def test_same_dimension_switch_is_detected_too(self, env):
        env.activate(MINI6)
        env.build()
        env.activate(MINI12)                      # 384-d -> 384-d
        assert env.assess()["level"] == "mandatory"

    def test_removed_item_is_recommended_and_reindex_clears_it(self, env):
        env.activate(MPNET)
        env.build()
        del env.state["glossary"]["term_2"]
        row = env.assess()
        assert row["level"] == "recommended"
        assert row["indexes"]["glossary"]["reason"] == "stale_entries"

        res = ris.reindex_project(env.db, env.project_id)
        assert res["ok"], res
        assert env.stored("glossary")["count"] == 2
        assert env.assess()["level"] == "not_needed"

    def test_added_item_is_only_optional(self, env):
        env.activate(MPNET)
        env.build()
        env.state["dc"]["DC-NEW"] = "Data Lineage. Tracks data from source to consumption."
        row = env.assess()
        assert row["level"] == "optional"
        assert row["indexes"]["dc"]["reason"] == "content_changed"

    def test_legacy_index_without_fingerprint(self, env):
        env.activate(MINI6)
        env.build()
        ris.delete_meta(env.db, env.project_id, "glossary"); env.db.commit()
        ris.delete_meta(env.db, env.project_id, "dc"); env.db.commit()
        assert env.assess()["indexes"]["glossary"]["reason"] == "legacy_unverified"   # same 384-d
        env.activate(MPNET)                                                          # 768-d
        assert env.assess()["indexes"]["glossary"]["reason"] == "legacy_dimension_mismatch"
        assert env.assess()["level"] == "mandatory"


class TestSelfHealingBuild:
    def test_corpus_run_after_a_model_switch_rebuilds_instead_of_falling_back(self, env):
        """Without prepare_store, backend.add fails on the new dimension and the run
        silently degrades to KeywordBackend."""
        env.activate(MINI6)
        env.build()
        env.activate(MPNET)
        gi, dci = env.build()
        assert gi.backend_name == env.backend_name, "fell back to keyword matching"
        assert dci.backend_name == env.backend_name
        assert env.stored("glossary")["dim"] == 768
        assert ris.load_meta(env.db, env.project_id, "glossary")["fingerprint"]["model_id"] == MPNET
        assert env.assess()["level"] == "not_needed"

    def test_empty_source_empties_the_store(self, env):
        env.activate(MPNET)
        env.build()
        env.state["glossary"].clear()
        env.build()
        # The backend recreates an empty collection on construction; what matters is that
        # no stale vectors and no stale fingerprint survive.
        assert env.stored("glossary")["count"] == 0
        assert ris.load_meta(env.db, env.project_id, "glossary") is None
        assert env.assess()["indexes"]["glossary"]["reason"] == "no_source_items"

    def test_prepare_store_is_a_noop_for_a_compatible_store(self, env):
        env.activate(MPNET)
        env.build()
        assert ris.prepare_store(env.project_id, "glossary", source_count=3) is None
        assert env.stored("glossary")["count"] == 3

    def test_in_memory_backend_is_left_alone(self, env, monkeypatch):
        monkeypatch.setattr(env.vis, "active_persistent_backend", lambda: None)
        monkeypatch.setattr(env.vis, "inspect_store",
                            lambda p, t: {"backend": None, "exists": False, "count": 0, "dim": None})
        assert ris.prepare_store(env.project_id, "glossary", source_count=3) is None


class TestReindexProject:
    def test_reindex_moves_the_index_to_the_new_model(self, env):
        env.activate(MINI6)
        env.build()
        env.activate(BGE)
        assert env.assess()["level"] == "mandatory"

        res = ris.reindex_project(env.db, env.project_id)
        assert res["ok"], res
        assert res["indexes"]["glossary"] == {"items": 3, "stored": 3, "dim": 1024,
                                              "backend": env.backend_name, "ok": True}
        assert env.stored("dc")["dim"] == 1024
        assert env.assess()["level"] == "not_needed"

    def test_model_load_failure_leaves_the_existing_index_untouched(self, env, monkeypatch):
        env.activate(MINI6)
        env.build()
        env.activate(MPNET)

        def boom(model_id):
            raise OSError("download failed")
        monkeypatch.setattr(emb, "_load_encoder", boom)
        emb._ENCODER_CACHE.clear()

        res = ris.reindex_project(env.db, env.project_id)
        assert res["ok"] is False and "could not be loaded" in res["error"]
        assert env.stored("glossary") == {"backend": env.kind, "exists": True, "count": 3, "dim": 384}
        assert ris.load_meta(env.db, env.project_id, "glossary") is not None

    def test_silent_fallback_is_reported_as_failure(self, env, monkeypatch):
        """If the build quietly degrades to keyword matching, the job must not claim success."""
        env.activate(MPNET)

        def failing_add(self, ids, documents, metadatas):
            raise RuntimeError("disk full")
        monkeypatch.setattr(env.backend_cls, "add", failing_add)

        res = ris.reindex_project(env.db, env.project_id)
        assert res["ok"] is False
        assert "expected 3 vectors" in res["error"] and "KeywordBackend" in res["error"]

    def test_optional_quality_check_is_reported(self, env, monkeypatch):
        env.activate(MPNET)
        import packages.decisions.services.rag_quality_service as rq
        monkeypatch.setattr(rq, "run_rag_quality_check", lambda db, pid, k=15: {
            "ok": True, "queries_run": 4, "precision_at_k": 0.5, "recall_at_k": 0.9, "mrr": 0.7, "alerts": []})
        res = ris.reindex_project(env.db, env.project_id, run_quality_check=True)
        assert res["ok"] and res["quality"]["recall_at_k"] == 0.9

    def test_quality_check_errors_do_not_fail_the_reindex(self, env, monkeypatch):
        env.activate(MPNET)
        import packages.decisions.services.rag_quality_service as rq

        def boom(db, pid, k=15):
            raise RuntimeError("no signals")
        monkeypatch.setattr(rq, "run_rag_quality_check", boom)
        res = ris.reindex_project(env.db, env.project_id, run_quality_check=True)
        assert res["ok"] is True and res["quality"]["ok"] is False


class TestReindexJob:
    def _wait(self, timeout=30.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = ris.get_job_state()
            if job and job["state"] != "running":
                return job
            time.sleep(0.1)
        raise AssertionError("re-index job did not finish")

    def test_job_runs_to_completion_and_is_persisted(self, env):
        env.activate(MINI6)
        env.build()
        env.activate(MPNET)

        job = ris.start_reindex_job(env.db, [env.project_id], requested_by=None)
        assert job["state"] == "running" and job["total"] == 1

        done = self._wait()
        assert done["state"] == "done" and done["errors"] == 0 and done["done"] == 1
        assert done["projects"][0]["status"] == "done"
        assert env.assess()["level"] == "not_needed"

        ris.reset_job_state_for_tests()                      # simulate a restart
        persisted = ris.get_job_state()
        assert persisted["persisted"] is True and persisted["state"] == "done"
        assert persisted["projects"][0]["name"] == "RAG test project"

    def test_failures_are_counted(self, env, monkeypatch):
        env.activate(MPNET)

        def boom(model_id):
            raise OSError("offline")
        monkeypatch.setattr(emb, "_load_encoder", boom)
        emb._ENCODER_CACHE.clear()

        ris.start_reindex_job(env.db, [env.project_id])
        done = self._wait()
        assert done["errors"] == 1 and done["projects"][0]["status"] == "error"
        assert "could not be loaded" in done["projects"][0]["result"]["error"]

    def test_second_job_is_refused_while_one_is_running(self, env):
        ris._current_job = {"id": "x", "state": "running", "projects": []}
        try:
            with pytest.raises(ris.ReindexBusy):
                ris.start_reindex_job(env.db, [env.project_id])
        finally:
            ris.reset_job_state_for_tests()

    def test_empty_selection_is_rejected(self, env):
        with pytest.raises(ValueError):
            ris.start_reindex_job(env.db, [])


class TestEncoderCache:
    def test_one_load_per_model(self, env, monkeypatch):
        calls = []

        def counting(model_id):
            calls.append(model_id)
            emb._RUNTIME_DIMS[model_id] = emb.get_model_spec(model_id)["dim"]
            return FakeEncoder(emb.get_model_spec(model_id)["dim"])
        monkeypatch.setattr(emb, "_load_encoder", counting)
        emb._ENCODER_CACHE.clear()

        for _ in range(5):
            emb.encode_queries(MPNET, ["hello"])
        assert calls == [MPNET]

    def test_cache_keeps_at_most_two_models(self, env):
        emb._ENCODER_CACHE.clear()
        for m in (MINI6, MINI12, MPNET):
            emb.get_encoder(m)
        assert list(emb._ENCODER_CACHE) == [MINI12, MPNET]

    def test_prefixes_are_applied(self, env, monkeypatch):
        seen = {}

        class Spy(FakeEncoder):
            def encode(self, texts, **kw):
                seen["texts"] = list(texts)
                return super().encode(texts, **kw)
        monkeypatch.setattr(emb, "_load_encoder", lambda m: Spy(1024))
        emb._ENCODER_CACHE.clear()

        emb.encode_queries("Qwen/Qwen3-Embedding-0.6B", ["find terms"])
        assert seen["texts"][0].startswith("Instruct:") and seen["texts"][0].endswith("find terms")
        emb.encode_documents("Qwen/Qwen3-Embedding-0.6B", ["a document"])
        assert seen["texts"] == ["a document"]            # no doc prefix for this model

"""
run_context_service — run manifest and context snapshot (V75-1 step 2, SPEC-arrival-journal-and-replay §5, §6.2).

A corpus run gets its passages and its context through two objects built here:

* the **manifest** (``analysis_run_manifests``): the passages in processing order, each with the SHA-256 of the
  text sent to the model, the order rule, the LLM, the prompt version and the hashes of the context. Written once
  at run start; the run loop follows it, and ``processed`` records how far it got.
* a **context source**: ``LiveContext`` builds every context input from the database (as the run always did) and
  writes the **snapshot** (``analysis_run_context_snapshots``, compressed JSON); ``SnapshotContext`` reads a
  snapshot back, so a replay sends the prompt the original run sent (decided 13 December 2026: option B).

The prompt builders and ``detect_node_signals`` are unchanged: only the place that builds their parameters moves.

Order rule (decided 13 December 2026): a collection made only of e-mails is read in written order (sending date,
oldest first: ``written_asc``); any other run in its corpus order.
"""
from __future__ import annotations

import hashlib
import json
import logging
import zlib
from typing import Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field

logger = logging.getLogger("strada.run_context")

SNAPSHOT_VERSION = 1
SAVE_EVERY_DOCS = 5          # the snapshot is written at start, every few documents and at the end


def _sha(value) -> str:
    raw = value if isinstance(value, (bytes, bytearray)) else json.dumps(value, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()


def passage_hash(passage) -> str:
    """SHA-256 of the passage text the run sends to the model (prefix-fused, as in _run_single_doc)."""
    from core.pipeline.signal_service import _prefix_fuse
    return hashlib.sha256((_prefix_fuse(passage) or "").encode("utf-8")).hexdigest()


def doc_passages(db: Session, doc) -> list:
    """The passages of a document a run sends to the model, in reading order (same rule as _run_single_doc)."""
    from core.models import DocumentPassage
    from packages.documents.services.mail_triage_service import analysable, is_mail
    passages = (db.query(DocumentPassage)
                .filter(DocumentPassage.document_id == doc.id,
                        (DocumentPassage.metadata_skipped == False) | (DocumentPassage.metadata_skipped == None))  # noqa: E712,E711
                .order_by(DocumentPassage.paragraph_index).all())
    return analysable(passages, {doc.id} if is_mail(doc) else ())


def order_rule_for(docs: list) -> str:
    from packages.documents.services.mail_triage_service import is_mail
    return "written_asc" if docs and all(is_mail(d) for d in docs) else "corpus_order"


def written_key(doc) -> str:
    """Sort key of the written order: the e-mail sending date (ingest key), else the document date."""
    return str(getattr(doc, "ingest_key", None) or getattr(doc, "document_date", None) or "9999") + f"|{doc.id:012d}"


def ordered_doc_ids(docs_by_id: dict, doc_ids: list, rule: str) -> list:
    if rule != "written_asc":
        return list(doc_ids)
    present = [d for d in doc_ids if d in docs_by_id]
    return sorted(present, key=lambda d: written_key(docs_by_id[d])) + [d for d in doc_ids if d not in docs_by_id]


def llm_profile(db: Session) -> dict:
    """The LLM a run calls: backend, model, the Ollama parameters in force and, when reachable, the model digest."""
    out: dict = {}
    try:
        from core.pipeline._anthropic import BACKEND_OLLAMA, _get_backend_config
        cfg = _get_backend_config(db)
        out["backend"] = cfg.get("backend")
        if cfg.get("backend") == BACKEND_OLLAMA:
            out["model"] = cfg.get("ollama_model")
            from packages.settings.services import llm_tuning_service as tuning
            out["params"] = tuning.effective(None, cfg.get("ollama_model") or "")
            try:
                info = tuning.model_info(cfg.get("ollama_url") or "", cfg.get("ollama_model") or "")
                if isinstance(info, dict) and info.get("digest"):
                    out["digest"] = info["digest"]
            except Exception as exc:  # noqa: BLE001 — an unreachable server only loses the digest
                logger.debug("model digest unavailable: %s", exc)
        else:
            from core.pipeline._anthropic import active_model
            out["model"] = active_model(cfg)
    except Exception as exc:  # noqa: BLE001 — the profile is a record, never a reason to stop a run
        logger.debug("llm profile incomplete: %s", exc)
    return out


def prompt_version() -> Optional[str]:
    try:
        from core.pipeline.signal_service import (NODE_DETECTION_SYSTEM_PROMPT, NODE_DETECTION_USER_PROMPT,
                                                  _compute_prompt_version)
        return _compute_prompt_version(NODE_DETECTION_SYSTEM_PROMPT + NODE_DETECTION_USER_PROMPT)
    except Exception:  # noqa: BLE001
        return None


# ── manifest ─────────────────────────────────────────────────────────────────

def get_manifest(db: Session, run_id: int):
    from core.models import AnalysisRunManifest
    return db.get(AnalysisRunManifest, run_id)


def manifest_passages(manifest) -> list:
    return safe_json_field(manifest.passages, default=[], expect_type=list) if manifest else []


def build_manifest(db: Session, run, docs_by_id: dict, doc_ids: list, *, order_rule: Optional[str] = None,
                   type_filter: Optional[set] = None):
    """Write the manifest of a run at its start: the passages it will read, in its order. Returns the row."""
    from core.models import AnalysisRunManifest
    rule = order_rule or order_rule_for([docs_by_id[d] for d in doc_ids if d in docs_by_id])
    plan = []
    for did in ordered_doc_ids(docs_by_id, doc_ids, rule):
        doc = docs_by_id.get(did)
        if doc is None or doc.status != "parsed":
            continue
        if type_filter and (doc.document_type or "other") not in type_filter:
            continue
        plan.extend([p.id, doc.id, passage_hash(p)] for p in doc_passages(db, doc))
    row = AnalysisRunManifest(run_id=run.id, passages=json.dumps(plan), order_rule=rule,
                              llm=json.dumps(llm_profile(db), default=str), prompt_ver=prompt_version(),
                              processed=0)
    db.add(row)
    db.flush()
    return row


ENGINE_ANALYSIS = "analysis"


def engine_of(manifest) -> str:
    """``corpus`` (document by document, full context) or ``analysis`` (the single-pass engine)."""
    llm = safe_json_field(manifest.llm if manifest else None, default={}, expect_type=dict)
    return llm.get("engine") or "corpus"


def record_analysis_manifest(db: Session, run, passages: list) -> None:
    """The manifest of a run of the single-pass engine (core score_service): what it read, in its order. No context
    snapshot: that engine builds a smaller context, so its replays run on today's context. Never fails the run."""
    from core.models import AnalysisRunManifest
    try:
        if get_manifest(db, run.id) is not None:
            return
        db.add(AnalysisRunManifest(
            run_id=run.id, passages=json.dumps([[p.id, p.document_id, passage_hash(p)] for p in passages]),
            order_rule="upload", llm=json.dumps({**llm_profile(db), "engine": ENGINE_ANALYSIS}, default=str),
            prompt_ver=prompt_version(), processed=0))
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("run %s: manifest not recorded (%s) — it cannot be replayed", run.id, exc)


def doc_plan(manifest) -> list:
    """[(document_id, [passage_id, ...])] in manifest order, each document once."""
    out: list = []
    for pid, did, _h in manifest_passages(manifest):
        if out and out[-1][0] == did:
            out[-1][1].append(pid)
        else:
            out.append((did, [pid]))
    return out


def mark_processed(db: Session, manifest, n_passages: int) -> None:
    manifest.processed = (manifest.processed or 0) + n_passages


def note_passage(manifest, passage_id: int, **facts) -> None:
    notes = safe_json_field(manifest.passage_notes, default={}, expect_type=dict)
    notes.setdefault(str(passage_id), {}).update(facts)
    manifest.passage_notes = json.dumps(notes)


# ── context sources ──────────────────────────────────────────────────────────

class _Base:
    """What the run loop asks for. ``catalogs()`` gives the base of _build_doc_catalogs (the run's own prior
    signals are added per document by the loop, as before)."""
    kind = "base"

    def indexes(self) -> tuple: ...
    def rejected_signals(self) -> list: ...
    def catalogs(self) -> dict: ...
    def tensions_at(self, position: int): ...
    def annotation(self, doc_id: int, passage_id: int): ...
    def checkpoint(self, db: Session, final: bool = False) -> None: ...
    def close(self) -> None: ...


class LiveContext(_Base):
    """Builds the context from the database, as a run always did, and records it in the run's snapshot."""
    kind = "live"

    def __init__(self, db: Session, run, *, record: bool = True):
        self.db, self.run, self.record = db, run, record
        self.data: dict = {"version": SNAPSHOT_VERSION, "tensions_at": {}, "annotations": {}}
        self._indexes = None

    def indexes(self) -> tuple:
        from packages.documents.services.corpus_service import _build_corpus_indexes
        ou, ti, skos, gi, dci = _build_corpus_indexes(self.db, run_id=self.run.id, project_id=self.run.project_id)
        self._indexes = (ou, ti, skos, gi, dci)
        self.data.update({"ou_index": ou_to_dict(ou), "tensions_index": ti, "skos_intermap_index": skos})
        try:
            from packages.documents.services.vector_index_service import (_resolve_model_id_for,
                                                                          collect_dc_documents,
                                                                          collect_glossary_documents)
            self.data["glossary_docs"] = list(collect_glossary_documents(self.db, project_id=self.run.project_id))
            self.data["dc_docs"] = list(collect_dc_documents(self.db, project_id=self.run.project_id))
            self.data["embedding_model"] = _resolve_model_id_for(self.run.project_id)
        except Exception as exc:  # noqa: BLE001 — retrieval is then rebuilt from the database at replay
            logger.debug("RAG sources not recorded: %s", exc)
        return self._indexes

    def rejected_signals(self) -> list:
        from packages.documents.services.corpus_service import _get_rejected_signals_context
        rs = _get_rejected_signals_context(self.db, project_id=self.run.project_id)
        self.data["rejected_signals"] = rs
        return rs

    def catalogs(self) -> dict:
        from packages.documents.services.corpus_service import base_catalogs
        cat = base_catalogs(self.db, self.run.project_id)
        self.data["catalogs"] = cat
        self.data["settings"] = _settings(self.db)
        return cat

    def tensions_at(self, position: int):
        from packages.documents.services.tension_service import build_tensions_index
        ti = build_tensions_index(self.db, project_id=self.run.project_id)
        self.data["tensions_at"][str(position)] = ti
        return ti

    def annotation(self, doc_id: int, passage_id: int):
        from packages.documents.services.corpus_service import _get_passage_annotation_injection
        a = _get_passage_annotation_injection(db=self.db, project_id=self.run.project_id, doc_id=doc_id,
                                              passage_id=passage_id)
        if a:
            self.data["annotations"][str(passage_id)] = a
        return a

    def checkpoint(self, db: Session, final: bool = False) -> None:
        if self.record:
            save_snapshot(db, self.run.id, self.data)

    def close(self) -> None:
        return None


class SnapshotContext(_Base):
    """Reads a run's snapshot back: the replay sends the context the original run sent. The two retrieval indexes
    are rebuilt from the recorded terms and DCs under a store of their own, dropped when the replay ends."""
    kind = "snapshot"

    def __init__(self, db: Session, source_run_id: int, replay_run, *, keep_live_tensions: bool = False):
        self.db, self.replay = db, replay_run
        data = load_snapshot(db, source_run_id)
        if data is None:
            raise ValueError(f"Run #{source_run_id} has no context snapshot: it cannot be replayed with its context.")
        self.data = data
        self._stores: list = []

    def indexes(self) -> tuple:
        d = self.data
        gi = self._rebuild("glossary", d.get("glossary_docs"))
        dci = self._rebuild("dc", d.get("dc_docs"))
        return ou_from_dict(d.get("ou_index")), d.get("tensions_index") or {}, d.get("skos_intermap_index") or {}, gi, dci

    def _rebuild(self, kind: str, docs):
        if not docs:
            return None
        from packages.documents.services.vector_index_service import _index_with_backend
        store = f"replay{self.replay.id}_{kind}"
        self._stores.append(store)
        ids, documents, metas = docs
        return _index_with_backend(self.replay.project_id, store, ids, documents, metas)

    def rejected_signals(self) -> list:
        return self.data.get("rejected_signals") or []

    def catalogs(self) -> dict:
        return self.data.get("catalogs") or {}

    def tensions_at(self, position: int):
        recorded = self.data.get("tensions_at", {})
        return recorded.get(str(position), self.data.get("tensions_index") or {})

    def annotation(self, doc_id: int, passage_id: int):
        return self.data.get("annotations", {}).get(str(passage_id))

    def checkpoint(self, db: Session, final: bool = False) -> None:
        return None

    def close(self) -> None:
        from packages.documents.services.vector_index_service import drop_store
        for s in self._stores:
            try:
                drop_store(self.replay.project_id, s)
            except Exception as exc:  # noqa: BLE001
                logger.debug("replay store %s not dropped: %s", s, exc)


def _settings(db: Session) -> dict:
    out = {}
    try:
        from core.models import get_setting
        for k in ("signal.scoring.thresholds", "mail.boilerplate.version", "llm.ollama.params"):
            v = get_setting(db, k, None)
            if v is not None:
                out[k] = v
    except Exception as exc:  # noqa: BLE001
        logger.debug("settings not recorded: %s", exc)
    return out


# ── OUIndex (de)serialisation ────────────────────────────────────────────────

def ou_to_dict(ou) -> Optional[dict]:
    if ou is None:
        return None
    g = getattr(getattr(ou, "dc_graph", None), "_graph", None)
    edges = [[u, v, dict(a)] for u, v, a in g.edges(data=True)] if g is not None else []
    return {"ou_by_name": ou.ou_by_name, "osu_by_name": ou.osu_by_name,
            "dc_mappings_by_ou": {str(k): v for k, v in ou.dc_mappings_by_ou.items()},
            "dom_dc_by_mapping": {str(k): v for k, v in ou.dom_dc_by_mapping.items()},
            "dc_neighbors": ou.dc_neighbors, "dc_graph_edges": edges}


def ou_from_dict(d: Optional[dict]):
    if not d:
        return None
    from core.pipeline.dc_graph_service import DCGraph, _nx
    from core.pipeline.passage_enrichment_service import OUIndex
    G = _nx().DiGraph()
    for u, v, a in d.get("dc_graph_edges", []):
        G.add_edge(u, v, **a)

    def _key(k):
        return int(k) if str(k).isdigit() else k
    return OUIndex(ou_by_name=d.get("ou_by_name", {}), osu_by_name=d.get("osu_by_name", {}),
                   dc_mappings_by_ou={_key(k): v for k, v in d.get("dc_mappings_by_ou", {}).items()},
                   dom_dc_by_mapping={int(k): v for k, v in d.get("dom_dc_by_mapping", {}).items()},
                   dc_neighbors=d.get("dc_neighbors", {}), dc_graph=DCGraph(_graph=G))


# ── snapshot storage ─────────────────────────────────────────────────────────

def save_snapshot(db: Session, run_id: int, data: dict) -> None:
    from core.models import AnalysisRunContextSnapshot
    raw = json.dumps(data, sort_keys=True, default=str).encode("utf-8")
    row = db.get(AnalysisRunContextSnapshot, run_id)
    if row is None:
        row = AnalysisRunContextSnapshot(run_id=run_id, snapshot=b"", sha256="")
        db.add(row)
    row.snapshot, row.sha256 = zlib.compress(raw, 6), hashlib.sha256(raw).hexdigest()
    row.embedding_model = data.get("embedding_model")


def load_snapshot(db: Session, run_id: int) -> Optional[dict]:
    from core.models import AnalysisRunContextSnapshot
    row = db.get(AnalysisRunContextSnapshot, run_id)
    if row is None:
        return None
    raw = zlib.decompress(row.snapshot)
    if hashlib.sha256(raw).hexdigest() != row.sha256:
        raise ValueError(f"The context snapshot of run #{run_id} is damaged (hash mismatch).")
    return json.loads(raw)


def context_hashes(data: dict) -> dict:
    keys = ("catalogs", "tensions_index", "skos_intermap_index", "ou_index", "glossary_docs", "dc_docs",
            "rejected_signals", "settings")
    return {k: _sha(data.get(k)) for k in keys if k in data}

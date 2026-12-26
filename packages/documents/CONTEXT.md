# packages/documents — documents, runs, signals

> v0.75. The largest module. Read `IA Markdowns/CONTEXT-03-corpus-signaux.md` first; every service is listed in
> `IA Markdowns/CODE-MAP.md`.

Chain of evidence: **document → passage → signal → level, tension, rupture or decision case**.

| Group | Services |
|---|---|
| Documents | `document_service`, `document_version_service`, `document_deletion_service`, `document_type_service`, `ingestion_queue`, `mail_triage_service`, `triage_service`, `metadata_hints_service` |
| Runs | `corpus_service`, `analysis_service`, `run_context_service`, `replay_service`, `flux_service`, `run_handover_service` |
| Signals | `signal_service`, `strong_signal_service`, `signal_targets_service`, `anchor_check_service`, `bulk_review_service`, `temporal_service`, `node_assessment_service` |
| Contradictions | `tension_service`, `rupture_service` |
| Search | `vector_index_service`, `rag_index_service` |
| Journeys | `analyst_service`, `semantic_service`, `arrival_service` |
| Quality | `signal_quality_service` |
| Annotations | `annotation_service` (see `CONTEXT-09`) |

JSON: `api/v1.py`, `annotations_v1.py`, `tensions_v1.py`, `signal_quality_v1.py`, `stakeholders_v1.py`. Pages:
`api/routes/documents_crud.py`, `corpus_routes.py`, `analysis_routes.py`, `signal_routes.py`, `metadata_routes.py`,
`analyst_routes.py`, `semantic_routes.py`.

Rules: a signal quotes its passage or is dropped; an undated signal is not validated; no AI call while the database is being
written; deleting a document removes only what came from it.

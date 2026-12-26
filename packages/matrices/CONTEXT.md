# packages/matrices — chain, matrices, realizations

> v0.75. Read `IA Markdowns/CONTEXT-02-referentiel-dom.md` and `CONTEXT-realization-plan.md`.

`models/__init__.py` holds `MATRICES` (four keys: `bt_cc`, `cc_bp`, `bp_dc`, `dc_re`) and the scoring options.

| Group | Services |
|---|---|
| Matrices | `edge_service`, `dom_service`, `ai_calibration_service` |
| Nodes | `node_service`, `node_discovery_service`, `structure_service` |
| Realizations | `re_plan_service`, `re_effect_service`, `re_milestone_service`, `re_actor_service`, `re_followup_service`, `re_ai_service`, `dc_re_link_service`, `need_proposal_service` |
| Roadmap | `critical_path_service`, `roadmap_demo_seed` |

JSON: `api/v1.py`. Pages: `api/routes/matrix.py`, `matrix_batch.py`, `nodes.py`, `critical_path.py`, `capability_roadmap.py`,
`structure_routes.py`.

The current level of a link is the analyst's; the AI suggests impact and target. Nothing here writes the state of a capability.

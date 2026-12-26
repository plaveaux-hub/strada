# CONTEXT 02 — Strategy chain, matrices and relations

> v0.75 · December 2026

## Concepts

- **Five levels**: Business Target → Critical Capability → Business Process → Data Capability → Realization. The first
  three and the realizations are the organisation's own (`project_nodes`, `level` = `business_target`,
  `critical_capability`, `business_process`, `realization`; tree through `parent_id`). Data capabilities are nodes of the
  DOM taxonomy (`dom_nodes`) activated in the project (`dom_activations`).
- **Four matrices** (`project_edges`):

| Key | Type | Scored |
|---|---|---|
| `bt_cc` | IMP | impact, current level, target level |
| `cc_bp` | ICT | impact, current level, target level |
| `bp_dc` | ICT | impact, current level, target level |
| `dc_re` | IDF | impact, fulfilment |

- **Levels**: Absent, Basic, On Par, Leading; each with its reason. See `CONTEXT-commitment-levels.md`.
- **Native capabilities** (`dc_natives`): the organisation's own capabilities, mapped to one or more DOM anchors.
- **DC-DC relations**: the DOM reference (OWL), and the project's own (`dc_dom_edges`, `dc_relation_refinements`).
  `relations_service` tells which are in force.

## Files

| File | Role |
|---|---|
| `packages/matrices/models/__init__.py` | `MATRICES`, scoring options |
| `packages/matrices/services/edge_service.py` | Scores |
| `packages/matrices/services/node_service.py`, `node_discovery_service.py` | Nodes; proposals from the documents |
| `packages/matrices/services/structure_service.py` | Placeholder capabilities and processes, links moved |
| `packages/matrices/services/re_plan_service.py` and the other `re_*` | Realizations: see `CONTEXT-realization-plan.md` |
| `api/routes/matrix.py`, `matrix_batch.py`, `nodes.py` | Pages; AI suggestions, one cell or a batch |
| `api/routes/dc_matrix.py`, `packages/readiness/services/relations_service.py` | DC-DC relations and mappings |
| `core/pipeline/dc_graph_service.py` | NetworkX graph: upstream, downstream, sub-graph, path, cycle |

## Pages

`/projects/{id}/nodes/{level}`, `/projects/{id}/capabilities`, `/projects/{id}/matrix/{matrix_key}`,
`/projects/{id}/dc-matrix`, `/projects/{id}/structure`, `/projects/{id}/critical-path`,
`/projects/{id}/capability-roadmap`.

## Do not break

- On matrix links and capabilities the **current level is always the analyst's**: the AI suggests impact and target only.
- A cell is one row per project, matrix type, source and target: update it, never add a second one.
- The organisation's name of a capability never replaces the anchor's.
- Batches run as a task process, not inside the request.

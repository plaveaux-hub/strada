# packages/taxonomy — DOM taxonomy

> v0.75. Read `IA Markdowns/CONTEXT-06-semantique-vocabulaire.md`.

| Service | Role |
|---|---|
| `taxonomy_service` | Tree, the 15 sections of a capability, activation in a project, statistics |
| `relations_graph_service` | Graph of the relations: the DOM reference, or those in force in a project |

Loaded at start from `data/dom-v2_1-complete.owl` (content v2.3.4) by `core/taxonomy.py`; `core/taxonomy_prerequisites.py`
reads the relations, prerequisites and readiness profiles. 102 nodes: 4 macro-processes, 14 capabilities, 84 sub-capabilities.
The application never modifies them: see the proposals in `packages/readiness`.

JSON: `api/v1.py`. Pages: `api/routes/taxonomy.py` (`/taxonomy`, `/taxonomy/relations`, `/projects/{id}/capabilities`).

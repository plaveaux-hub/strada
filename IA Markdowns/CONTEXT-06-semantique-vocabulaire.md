# CONTEXT 06 — Vocabulary and taxonomy

> v0.75 · December 2026. Work of the semantic engineer; page *My vocabulary work* (`/projects/{id}/vocabulary-work`).

## Concepts

- **Glossary** (`glossary_terms`) — shared by the installation; a project activates domains. A term goes draft →
  validated. Only validated terms reach the prompts and the search index.
- **Twelve relation types**: broader / narrower, related, synonym, abbreviation_of / has_abbreviation, part_of / has_part,
  defined_by / defines, used_in / uses. Enter one direction; the inverse is worked out.
- **SKOS mapping** (`skos_inter_mappings`) — a DOM capability against the organisation's vocabulary: exactMatch,
  closeMatch, broadMatch, narrowMatch, relatedMatch. `compute_discount()` gives its weight:

| State | Discount |
|---|---|
| validated, exact or close | 1.0 |
| validated, broad or narrow | 0.9 |
| validated, related | 0.85 |
| not validated, second pass | confidence × 0.8 |
| not validated, first pass | confidence × 0.6 |
| rejected, or none | 0.5 |

- **Lexicon** — terms found in the documents and not in the glossary (`/projects/{id}/lexicon`): promote or ignore.
- **DOM taxonomy** — `data/dom-v2_1-complete.owl` (the file keeps its name; its content is v2.3.1): 4 macro-processes,
  14 capabilities, 84 sub-capabilities. Loaded at start by `core/taxonomy.py`, never modified by the application.

## Proposals to the DOM model

A semantic engineer changes neither the project's DC-DC relations nor the reference. They propose a change to the
reference with its evidence; other semantic engineers discuss it and give an opinion, a CDO validates it, the holders of
the capabilities concerned are told, and the author accepts or refuses it. An accepted proposal closes when an OWL that contains it is
loaded. `reference_proposal_service`, `proposal_exchange_service`; pages `/projects/{id}/reference-proposals/{id}` and
`/admin/reference-proposals`; `SPEC-reference-relation-proposals.md`.

## Files

| File | Role |
|---|---|
| `packages/glossary/services/` | Terms, relations, domains, workflow, history, imports (Excel, OWL / RDF), usage detection |
| `packages/glossary/services/skos_mapping_service.py` | Mappings: scaffold, arbitration, coverage |
| `packages/documents/services/semantic_service.py` | My vocabulary work, health of the layer, calibration |
| `packages/documents/services/vector_index_service.py` | Closest terms and capabilities for a passage |
| `api/routes/semantic_routes.py`, `glossary.py`, `lexicon.py`, `taxonomy.py`, `reference_proposals.py` | Pages |

## Do not break

- The scoring thresholds apply to every project: a change needs a written reason and enough arbitrations.
- A new relation type needs its inverse, its label and the form.

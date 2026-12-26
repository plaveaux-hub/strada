# packages/glossary — business glossary

> v0.75. Read `IA Markdowns/CONTEXT-06-semantique-vocabulaire.md`.

| Service | Role |
|---|---|
| `term_service`, `definition_service`, `translation_service` | Terms, definitions per language |
| `relation_service` | Twelve relation types; one direction stored, the inverse worked out |
| `domain_service` | Domains, and those a project activates |
| `workflow_service`, `history_service`, `comment_service` | Draft → validated → archived, versions, discussion |
| `import_service`, `ontology_import_service`, `glossary_seed_service`, `dom_definition_init_service` | Excel, OWL / RDF / SKOS, DOM terms |
| `usage_detection_service` | Where a term is used; longest match first |
| `skos_mapping_service` | DOM ↔ organisation vocabulary, with its discount |
| `lexicon_service`, `wikipedia_service` | Tooltips, lookup |

JSON: `api/v1.py`, `api/skos_v1.py`. Pages: `api/routes/glossary.py`, `lexicon.py`.

- Only validated terms feed the prompts.
- Removing a domain from a project removes the relations found automatically in it.
- `_tenant.py` keeps old rows readable; do not extend it.

# STRADA — Backlog transfert (19 avril 2026)

> **Record of April 2026.** Replaced by `BACKLOG_PHASES.md`; nothing here is a current plan.

# À coller dans les instructions du nouveau projet Claude

## Version courante : v0.72-p7

---

## Backlog ANA — Analyse applicative

| ID | Item | Priorité | Détail |
|---|---|---|---|
| ANA-03 | Negative example injection | P2 | 10 derniers signaux rejetés injectés dans prompt signal_service.py comme contre-exemples. Réduction faux positifs. |
| ANA-04 | `frequency` visible + filtre multi-sources | P2 | Signal.frequency affiché sur les cards review.html + filtre "signaux vus dans N+ documents". |
| ANA-05 | Score confiance composite | P2 | Combiner ai_confidence × frequency × présence glossaire × cohérence PPSD → score de tri automatique. |
| ANA-06 | Graphe tension inter-DC force-directed | P2 | SVG/Canvas — DCs comme nœuds, tensions comme arêtes colorées. Remplace liste texte dans tensions.html. |
| ANA-07 | Projection TIF superposée trajectoire PPSD | P2 | Superposer FutureProjection sur le graphe Chart.js trajectoire dans dc_dashboard/detail.html. |
| ANA-08 | Détection tensions inter-périodes | P3 | Signal reinforcement baseline contredit par signal degradation période suivante → retournement détecté. |
| ANA-09 | CTA Signal → DecisionCase | P3 | Bouton visible sur signal cards forts dans review.html → route /signals/{id}/create-decision-case. |
| ANA-10 | Pondération motivation dans SDRI | P3 | signal motivation=risk pèse plus que motivation=opportunity dans calcul SDRI. |

## Backlog CI / Qualité

| ID | Item | Priorité | Détail |
|---|---|---|---|
| CI-01 | Audit Jinja2-in-script sur tous les templates existants | P1 | Scanner systématiquement tous les `.html` du projet pour détecter les `{% if/for %}` résiduels dans les `<script>` — 4 occurrences trouvées et corrigées en v0.71. Check #4 dans `scripts/pre-commit` prévient les régressions futures. |
| CI-02 | Couverture check pre-commit sur CI GitHub Actions | P2 | Exécuter `scripts/pre-commit` (checks 1-4) dans `.github/workflows/ci.yml` sur toutes les PRs. Actuellement les checks ne s'exécutent qu'en local. |

## Backlog Infrastructure P3

| Item | Effort | Détail |
|---|---|---|
| PostgreSQL + pgvector | ~6j | Swap transparent via VectorBackend (ARCH-02 préparé). |
| SSO/OIDC | ~5j | Nécessite IdP externe (Keycloak, Azure AD…). |
| ORG-IMPORT-01 LDAP | ~3j | Import OrgUnits+Stakeholders via XLS/CSV ou LDAP/AD. Origine UAT Petronor. |

## Décisions architecturales fermées

| ID | Décision | Date |
|---|---|---|
| ARCH-01 | DC-DC taxonomy = NetworkX DiGraph (`dc_graph_service.py`) | Avril 2026 |
| ARCH-02 | ChromaDB SQLite mode, interface VectorBackend abstraite | Avril 2026 |
| ARCH-03 | Multi-BU : projet partagé ou séparé au choix | Avril 2026 |

## Règles techniques importantes

- `scope["full"]` est faux pour les writes — toujours `get_project_role()`
- SQLite `text()` : expansion manuelle pour `IN` clauses
- FastAPI : routes fixes avant paramètres path (`/signal-dashboard` avant `/{doc_id}`)
- Jinja2 : pas de `{% if %}` dans `<script>` — utiliser `{{ var | tojson }}`
- `db.commit()` pas `db.flush()` pour visibilité cross-sessions
- Migration runner attend `run(engine)` pas `upgrade(conn)`
- CSP main.py : inclure `cdn.jsdelivr.net cdnjs.cloudflare.com fonts.googleapis.com fonts.gstatic.com` dans style-src, font-src, connect-src
- English only — code, commentaires, UI, commits (pas de français dans le code)
- **Jinja2 dans `<script>` : INTERDIT** — jamais de `{% if %}`, `{% for %}`, `{% endif %}`, `{% endfor %}` dans un bloc `<script>`. Le JS parser crash au parse time → tout le script block invalide → fonctionnalités silencieusement cassées. Règle : utiliser UNIQUEMENT `{{ var | tojson }}`. Pour les données complexes : pré-sérialiser dans la route Python et passer comme variable de contexte. Contrôle automatique : check #4 dans `scripts/pre-commit`.

## Stack

Python/FastAPI, SQLAlchemy, SQLite WAL, Jinja2, Anthropic API (claude-sonnet-4-5),
ChromaDB/sentence-transformers (RAG), rdflib (OWL), NetworkX (DC graph), HTMX.
LLM backends : anthropic | ollama | mock (AppSetting llm.backend).

## Modèle DOM

4 Macro-Processus (GOVERN, MANAGE, BUILD, RUN), 13 L2, 63 L3.
PPSD = People/Process/System/Data — 4 dimensions de chaque Data Capability.
Le CDO est toujours Accountable sur toutes les DCs.
BT → CC → BP → DC → RE = chaîne d'alignement stratégique.
Signal = unité analytique centrale. Arbitration HITL = validate/reject/reformulate/defer.

## Note sur STRADA

Outil de production CDO implémentant le DOM framework de Pascal Laveaux.
PAS un portfolio — outil fonctionnel pour praticiens CDO.
Pascal est CDO, seul développeur, auteur du DOM.

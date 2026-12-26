# STRADA — Architecture IA : Diagnostic & Backlog

> **Where it stands — v0.75, December 2026.** The plan of April 2026 below is delivered. Sections 1 to 3 keep the diagnosis
> and the reasoning of that time (in French); section 4, the principles, is still in force.
>
> | ID | Delivered as |
> |---|---|
> | AI-01 Neighbouring capabilities in the prompt | `core/pipeline/dc_graph_service.py` |
> | AI-02 Reasoned projection of a capability | `packages/tif/services/tif_agent_service.py` |
> | AI-03 Search of terms and capabilities | `packages/documents/services/vector_index_service.py`, `rag_index_service.py` |
> | AI-04 Open tensions in the prompt | `packages/documents/services/tension_service.py` |
> | AI-05 Prompt caching (Anthropic) | `build_cached_payload()` in `core/pipeline/_anthropic.py` |
> | AI-06 Measured quality of the detection | `packages/documents/services/signal_quality_service.py` |
>
> Added since: rejection of signals without a literal quote, anchor check after each run (`anchor_check_service.py`), native
> capabilities, run manifest and replay (`run_context_service.py`, `replay_service.py`), continuous intake
> (`flux_service.py`), models fixed per project (`model_pin_service.py`), Anthropic model chosen in the settings.
> How it works today: `CONTEXT-03-corpus-signaux.md` and `CONTEXT-11-pipeline-ia-task-manager.md`.

> Document produit en avril 2026 — Pascal Laveaux, CDO  
> Référence session : analyse architecture post-v0.42  
> Statut : **Backlog approuvé — prêt pour planification**

---

## 1. Diagnostic de l'architecture IA actuelle

### 1.1 Qualification

STRADA v0.42 implémente un **pipeline de prompting structuré avec grounding statique**.  
Ce n'est pas encore une architecture RAG au sens propre — le "retrieval" est fixe, pas dynamique.

```
Document passage
      │
      ▼
┌─────────────────────────────────────────────────────┐
│  CONTEXTE INJECTÉ (statique, chargé au début du run) │
│                                                       │
│  • Glossaire métier complet (tous termes)             │
│  • Liste DC actifs du projet (id + label + desc)      │
│  • Signaux précédents du corpus run (running context) │
│  • Métadonnées DOM du chunk (dom_dimension, etc.)     │
│  • En-tête document (titre, type, période)            │
└─────────────────────────────────────────────────────┘
      │
      ▼
  LLM (claude-sonnet-4-5)
  NODE_DETECTION_PROMPT — 8 432 chars
      │
      ▼
  Signal JSON → arbitration analyste → DCStateIndicator
```

### 1.2 Ce qui fonctionne bien

- **Grounding glossaire** : les termes métier guident l'inférence, réduisant les hallucinations terminologiques.
- **Rejection Gate** : filtre explicite "métrique brute vs perturbation structurelle DOM".
- **Métadonnées v0.32** : `dom_dimension`, `signal_class`, `evidence_type` pré-classent le chunk avant détection.
- **`assertion_type` v0.39** : distingue assertion directe (signal fort) vs inférence (signal faible) — enrichissement épistémique du signal, pas seulement sémantique.
- **Corpus run** : contexte cumulatif inter-documents — les signaux des docs précédents informent la détection sur les suivants.
- **SKOS inter-mapping** : alignement DOM ↔ référentiels entreprise avec facteur de confiance et discount SDRI.

### 1.3 Ce qui manque

| Manque | Conséquence opérationnelle |
|--------|---------------------------|
| Pas de retrieval vectoriel — le glossaire entier est injecté | Bruit de contexte sur gros glossaires ; mauvais anchoring DC sur passages ambigus |
| Les relations DC-DC (DCDOMEdge) ne sont pas visibles du LLM | Pas de raisonnement sur propagation d'impact inter-DC |
| Les tensions existantes ne sont pas injectées comme contexte | Le LLM peut produire un signal contradictoire sans savoir qu'une tension existe déjà |
| Les projections TIF ne sont pas visibles au moment de la classification | Déconnexion entre anticipation analytique et détection en temps réel |
| Pas de raisonnement multi-étapes sur la trajectoire | La projection TIF Phase 2 sera one-shot, pas chainée |

### 1.4 Le Knowledge Graph partiel existant

STRADA a les **données** d'un Knowledge Graph mais pas le **runtime** de raisonnement :

```
DOMNode (75 nœuds OWL)  ──── DCDOMEdge (depends_on / feeds / conditions) ──── DOMNode
     │                                                                              │
     │ SKOS                                                                         │ SKOS
     ▼                                                                              ▼
GlossaryTerm ─── SKOSInterMapping ─── enterprise concept (DCMapping / OrgUnit)
     │
     ▼
Signal ──── assertion_type + signal_class ──── DCStateIndicator
     │
     ▼
SignalTension ──── (signal_a, signal_b, dc_anchor_id)
```

Ce graphe existe en base SQLite. Il n'est pas encore exploité dynamiquement par le LLM au moment de la détection.

---

## 2. Recommandations architecturales

### AXE 1 — RAG dynamique : retrieval vectoriel du glossaire et des DC

**Priorité : Moyenne | Effort : Moyen | Prérequis : ChromaDB ou pgvector**

#### Problème précis

Le glossaire entier est injecté dans chaque prompt (jusqu'à 200 termes). 80 % sont non pertinents pour un passage donné. Le LLM filtre lui-même — travail cognitif inutile qui dilue la précision du DC anchor.

#### Solution

```
Au démarrage du corpus run :
  1. Vectoriser les termes du glossaire actif → GlossaryVectorIndex
  2. Vectoriser les DC actifs (label + description) → DCVectorIndex

Pour chaque passage :
  3. Encoder le passage → embedding
  4. Récupérer top-K termes glossaire les plus proches (K=15)
  5. Récupérer top-K DC les plus proches (K=10)
  6. Injecter uniquement ces sous-ensembles dans le prompt
```

#### Impact DOM

- Meilleur anchoring sur les DC corrects, notamment pour les signaux multi-DC.
- Permet de passer à des projets avec 200+ DC sans exploser la fenêtre de contexte.
- Réduction du coût token par appel.

#### Choix technique

- **Court terme (SQLite)** : ChromaDB en mode persistent SQLite — zéro infrastructure supplémentaire.
- **Moyen terme (PostgreSQL)** : pgvector — un seul store pour DB + vecteurs.
- Embedding : `text-embedding-3-small` (OpenAI) ou API Anthropic dès disponibilité.

#### Interfaces à créer

```python
# packages/documents/services/vector_index_service.py

def build_glossary_index(db, project_id) -> VectorIndex
def build_dc_index(db, project_id) -> VectorIndex
def retrieve_relevant_terms(index, passage_text, k=15) -> list[dict]
def retrieve_relevant_dcs(index, passage_text, k=10) -> list[dict]
```

```python
# Modification detect_node_signals() — core/pipeline/signal_service.py
# Remplacer glossary_json (complet) par glossary_json (top-K retrievé)
```

---

### AXE 2 — Knowledge Graph DC-DC dans le prompt de détection

**Priorité : Haute | Effort : Faible | Prérequis : Enrichir DC-DC matrix**

#### Problème précis

Le LLM détecte les signaux DC par DC, sans voir les interdépendances. Quand il identifie une dégradation sur DC-Data Quality, il ne sait pas que ce DC `feeds` DC-Predictive Analytics — et donc que la dégradation est potentiellement un signal secondaire sur le DC downstream.

#### Solution

Pour chaque signal candidat dont le DC anchor est identifié, injecter un sous-graphe centré :

```python
# helper à créer : packages/documents/services/dc_graph_service.py

def build_dc_subgraph(db, dc_anchor_id, depth=2) -> dict:
    """
    Retourne les relations DCDOMEdge jusqu'à depth=2 autour du DC anchor.
    Format compact pour injection dans le prompt.
    
    Exemple retourné :
    {
      "center": "DC-Data-Quality",
      "relations": [
        {"from": "DC-Data-Quality", "relation": "feeds", "to": "DC-Predictive-Analytics",
         "note": "Qualité données requise pour entraînement modèles ML"},
        {"from": "DC-Data-Governance", "relation": "conditions", "to": "DC-Data-Quality",
         "note": "Gouvernance conditionne la qualité mesurable"}
      ]
    }
    """
```

```
Injection dans NODE_DETECTION_PROMPT — section additionnelle :

**DC dependency context (for {dc_anchor}):**
{dc_subgraph_json}

Considérer ces relations pour :
- Proposer des signaux secondaires sur les DC downstream si pertinent
- Anticiper des tensions potentielles avec les DC upstream
- Qualifier l'intensité d'un signal selon son impact propagé
```

#### Impact DOM

- Détection proactive des tensions inter-DC avant arbitration manuelle.
- Signaux plus riches sur les DC downstream.
- Contribution directe à la valeur TIF : les inflexions de trajectoire sont contextualisées par la topologie du graphe.

#### Modèles ORM existants — rien à créer

```python
# core/models.py — déjà disponible
class DCDOMEdge(Base):
    source_dc_id  = Column(String(50))
    target_dc_id  = Column(String(50))
    relation_type = Column(String(30))  # feeds / depends_on / conditions / substitutes_partial / improves
    weight        = Column(Integer)     # 1-5
    confidence    = Column(Float)       # 0.0-1.0
    description   = Column(Text)
```

#### Condition préalable

Le DC-DC matrix doit être suffisamment peuplé (au moins les relations directes des DC actifs du projet). C'est le travail analytique amont que le CDO fait de toute façon dans STRADA — il suffit de le connecter au pipeline.

---

### AXE 3 — Agent TIF : raisonnement multi-étapes sur la trajectoire

**Priorité : Haute (valeur COMEX) | Effort : Moyen | Prérequis : ≥ 6 mois de DCStateHistory**

#### Problème précis

TIF Phase 2 est planifié pour produire des projections narratives LLM. La conception actuelle prévoit une génération one-shot. Mais une projection one-shot sans raisonnement explicite sur les patterns temporels est une extrapolation opaque — non défendable devant un COMEX.

#### Solution : chain-of-thought structuré sur la trajectoire DC

```
Entrées du prompt TIF Phase 2 :

1. Trajectoire PPSD historique (points chronologiques depuis DCStateHistory)
   → {date, dimension, previous_value, new_value, signal_ids, changed_by}

2. Signaux forts à l'origine de chaque inflexion (assertion_type=declarative)
   → {description, direction, temporality, doc_title, validated_at}

3. Tensions actives sur ce DC
   → {dimension_a, direction_a, dimension_b, direction_b, status}

4. Projections passées + taux de réalisation (FutureProjection.accuracy_score)
   → "3 projections faites, accuracy moyenne 0.62"

5. Sous-graphe DC-DC (Axe 2)
   → relations upstream/downstream

6. Contexte CollectionRun
   → période baseline vs cycles incrémentiaux
```

```
Raisonnement chain-of-thought demandé au LLM :

Étape 1 : Identifier le pattern dominant (amélioration / dégradation / stagnation / volatilité)
Étape 2 : Qualifier les forces motrices (signaux forts récents vs absence de signal)
Étape 3 : Évaluer les tensions non résolues comme facteurs de risque
Étape 4 : Considérer les DC upstream (via graphe) comme précurseurs
Étape 5 : Formuler la projection avec niveau de confiance explicite et conditions

Sortie attendue :
{
  "pattern": "degradation_continue",
  "confidence": "medium",  // high / medium / low
  "drivers": ["Aucun signal fort People depuis 3 cycles", "Tension non résolue DC-DQ/People vs Process"],
  "narrative": "Sur la base de 4 cycles consécutifs de dégradation sur la dimension People...",
  "conditions": ["Résolution de la tension People/Process", "Nomination Data Steward confirmée"],
  "horizon": "T+2 cycles",
  "risk_if_no_action": "Absent probable sur dimension People à T+2"
}
```

#### Interface à créer

```python
# packages/tif/services/tif_agent_service.py

def build_dc_trajectory_context(db, project_id, dc_anchor_id) -> dict:
    """
    Sérialise l'historique complet d'un DC pour le prompt TIF Phase 2.
    Inclut : DCStateHistory, Signal forts, Tensions, FutureProjection passées,
    CollectionRun metadata, DCDOMEdge subgraph.
    """

def generate_tif_projection(db, project_id, dc_anchor_id, api_key) -> dict:
    """
    Appel LLM avec chain-of-thought TIF.
    Retourne projection structurée + narrative.
    Crée un FutureProjection en base.
    """
```

#### Condition d'activation

- ≥ 6 points `DCStateHistory` dimension `ppsd` sur le DC (indicateur déjà affiché en UI depuis v0.40)
- ≥ 2 CollectionRun clos sur le projet

---

## 3. Backlog priorisé

```
BACKLOG IA — STRADA
═══════════════════

PRIORITÉ HAUTE
──────────────
[AI-01] AXE 2 — DC subgraph dans prompt de détection
  Sprint cible : v0.43
  Effort estimé : 3-4 jours
  Fichiers : 
    - packages/documents/services/dc_graph_service.py (NOUVEAU)
    - core/pipeline/signal_service.py (injection subgraph)
    - NODE_DETECTION_PROMPT (section DC dependency context)
  Tests : test_dc_graph_service.py (10 tests)
  Dépend de : DC-DC matrix peuplé (condition analytique, pas technique)
  KPI : réduction du taux signal "DC anchor = null" de 15%+ sur documents
        avec relations DC-DC définies

[AI-02] AXE 3 — TIF Agent chain-of-thought (Phase 2)
  Sprint cible : v0.44 (après 6 mois de données)
  Effort estimé : 5-7 jours
  Fichiers :
    - packages/tif/services/tif_agent_service.py (NOUVEAU)
    - packages/tif/api/tif_v1.py (endpoint /generate-projection)
    - web/templates/dc_dashboard/detail.html (bouton Générer projection)
  Tests : test_tif_agent_service.py (12 tests, mocked LLM)
  Dépend de : AI-01 (subgraph), ≥ 6 points DCStateHistory par DC
  KPI : accuracy_score projeté vs réalisé > 0.65 à T+2

PRIORITÉ MOYENNE
────────────────
[AI-03] AXE 1 — RAG vectoriel glossaire + DC
  Sprint cible : v0.45 (après PostgreSQL)
  Effort estimé : 4-6 jours
  Fichiers :
    - packages/documents/services/vector_index_service.py (NOUVEAU)
    - core/pipeline/signal_service.py (retrieval dynamique)
    - requirements.txt (chromadb ou pgvector)
  Tests : test_vector_index_service.py (8 tests)
  Dépend de : PostgreSQL déployé (pgvector) ou ChromaDB accepté
  KPI : réduction coût token par corpus run de 20%+
        amélioration DC anchor precision sur projets > 50 DC actifs

[AI-04] Injection des tensions existantes dans le prompt de détection
  Sprint cible : v0.43 (couplé AI-01)
  Effort estimé : 1 jour
  Fichiers : core/pipeline/signal_service.py
  Description : Pour chaque passage, injecter les tensions actives du DC
    anchor candidat. "DC-Data-Quality a une tension active People/Process
    non résolue — vérifier si ce signal y contribue ou la contredit."
  Tests : 3 tests supplémentaires dans test_signal_service.py

PRIORITÉ BASSE
──────────────
[AI-05] Prompt cache pour corpus runs répétitifs
  Sprint cible : v0.46
  Description : Utiliser Anthropic prompt caching sur le system prompt
    NODE_DETECTION_PROMPT (8 432 chars, invariant entre passages).
    Réduction latence et coût estimée à 40-60% sur corpus runs longs.
  Fichiers : core/pipeline/_anthropic.py

[AI-06] Évaluation automatique de la qualité de détection
  Sprint cible : v0.46
  Description : Comparer signaux détectés vs signaux validés/rejetés par
    l'analyste pour mesurer precision/recall par DC, par document_type,
    par dom_dimension. Alimenter un dashboard qualité pipeline dans les
    Settings admin.
  Fichiers : packages/documents/services/signal_quality_service.py (NOUVEAU)
```

---

## 4. Principes directeurs pour les développements IA futurs

### P1 — Le DOM reste souverain

Toute amélioration IA doit renforcer l'ancrage sur la taxonomie DOM, jamais le contourner. Le LLM est un moteur d'inférence au service du modèle — pas un remplaçant.

### P2 — Traçabilité non négociable

Chaque signal, chaque projection, chaque tension doit rester traçable à sa source documentaire et à la chaîne de raisonnement qui l'a produit. Les architectures "boîte noire" (MoE sans explication, CoT caché) sont incompatibles avec la gouvernance de données.

### P3 — Progressivité et séparabilité

Les axes 1, 2, 3 sont **indépendants** et peuvent être déployés séparément. L'Axe 2 (KG dans le prompt) n'attend pas l'Axe 1 (RAG vectoriel). L'Axe 3 (agent TIF) peut démarrer sans l'Axe 1. Éviter les refactorings globaux — enrichir le pipeline existant.

### P4 — Le CDO toujours Accountable

Aucune mise à jour automatique de `DCStateIndicator` sans arbitration explicite de l'analyste. Les projections LLM sont des propositions, pas des vérités. L'architecture IA de STRADA est **décision-support**, pas décision-autonome.

### P5 — Coût maîtrisé

Chaque appel LLM doit être justifié par une valeur analytique mesurable. Le prompt caching (AI-05) et le retrieval dynamique (Axe 1) sont des optimisations de coût autant que de qualité. Tout nouveau endpoint LLM doit logger le nombre de tokens consommés dans `AuditLog`.

---

## 5. Références techniques

| Concept | Implémentation STRADA actuelle | Évolution cible |
|---------|-------------------------------|-----------------|
| Grounding terminologique | `route_glossary()` — injection statique complète | `retrieve_relevant_terms()` — top-K vectoriel |
| Contexte structurel DC | Liste DC actifs (id + label) — flat | Sous-graphe DC-DC — topologique |
| Contexte temporel | Signaux corpus run précédents | DCStateHistory + CollectionRun timeline |
| Contexte tension | Absent du prompt de détection | Tensions actives du DC anchor |
| Raisonnement projection | One-shot FutureProjection | Chain-of-thought TIF agent |
| Alignement vocabulaire | SKOSInterMapping — discount SDRI | Idem + seed pour vector index |
| Modèle | `claude-sonnet-4-5` (configurable) | Idem — adapter prompt caching |

---

*Document maintenu dans `IA Markdowns/CONTEXT-ai-architecture.md`*  
*Mettre à jour à chaque sprint IA livré.*

---

## 6. Décisions architecturales — Statut

| ID | Question | Décision | Date | Commentaire |
|---|---|---|---|---|
| **ARCH-01** | DC-DC relations taxonomy : SKOS vs Knowledge Graph natif ? | ✅ Fermée v0.52 | SQL + dict in-memory (`dc_neighbors`). NetworkX non justifié. |
| **ARCH-02** | Vector store : ChromaDB SQLite ou attendre pgvector ? | ✅ **ChromaDB en première instance** | Avril 2026 | ChromaDB mode persistent SQLite — zéro infrastructure supplémentaire. Migration pgvector possible ultérieurement si PostgreSQL déployé. |
| **ARCH-03** | Modèle de déploiement multi-BU : projet partagé ou projets séparés ? | ✅ **Au choix des utilisateurs à l'implémentation** | Avril 2026 | L'architecture ne prescrit pas de modèle unique. Les deux options (projet partagé avec scoping BU, ou projets distincts par BU) seront supportées. La décision revient à chaque équipe déployant STRADA selon son contexte organisationnel. |

### Conséquences ARCH-02 — ChromaDB

- **Dépendance à ajouter** : `chromadb>=0.5` dans `requirements.txt`
- **Emplacement du store** : `db/vector_store/` (exclu de Git via `.gitignore`)
- **Initialisation** : au démarrage de l'app, après init migrations, si ChromaDB non trouvé → rebuild depuis DB
- **Rebuild triggers** : import OWL (taxonomie changée), activation DC (index DC changé), modification glossaire (index glossaire changé)
- **Impact AI-03** : `vector_index_service.py` utilisera `chromadb.PersistentClient` en première instance. L'interface sera abstraite (`VectorBackend`) pour permettre le swap pgvector sans réécriture des services appelants.

```python
# packages/documents/services/vector_index_service.py
# Interface abstraite — implémentation ChromaDB en v0.45

class VectorBackend(Protocol):
    def upsert(self, ids: list, documents: list, metadatas: list) -> None: ...
    def query(self, query_texts: list, n_results: int) -> list[dict]: ...

class ChromaBackend:
    """ChromaDB PersistentClient — SQLite mode, zero infra."""
    def __init__(self, path: str = "db/vector_store"): ...

class PgVectorBackend:
    """pgvector via SQLAlchemy — swap when PostgreSQL deployed."""
    ...
```

### Conséquences ARCH-03 — Multi-BU au choix

- **Aucun changement de modèle de données requis** : `ProjectMember` + `ProjectMemberScope` supportent déjà les deux patterns.
- **Pattern A — Projet partagé** : une seule instance STRADA, plusieurs `ProjectMember` avec `scope_type=dom_level` ou `scope_type=dc_anchor` pour isoler les BU.
- **Pattern B — Projets distincts** : une instance STRADA, N projets distincts, chaque BU gère son propre projet. Export ExCom et SDRI consolidés à prévoir si nécessaire.
- **Documentation à produire** : guide de déploiement multi-BU dans `Guides/` à l'implémentation de MOD-01 (v0.46).

---

## Ollama / phi3 — Contraintes GPU 4 Go (ajout Mai 2026)

### Configuration validée

| Paramètre | Valeur | Raison |
|---|---|---|
| `num_ctx` | 8192 | Suffisant après compression JSON (prompts ~4600 tokens, marge 1.5×) |
| `num_predict` | 1024 | Suffisant pour les JSON structurés STRADA |
| `parallel` | **1** | Contrainte VRAM — voir budget ci-dessous |
| `temperature` | 0.2 | Stabilité des réponses JSON |

### Budget VRAM phi3 sur 4 Go GPU

```
phi3 3.8B q4_0 (poids)     : ~2.3 Go
KV-cache num_ctx=8192      : ~816 MiB
Overhead CUDA               : ~200 Mo
Total parallel=1            : ~2.6 Go ✅ dans les clous
Total parallel=4            : ~4.5 Go ❌ OOM
```

### Lancement Ollama recommandé

```bash
OLLAMA_NUM_PARALLEL=1 ollama serve
# ou
ollama serve --parallel 1
```

STRADA est séquentiel côté pipeline (boucle passage par passage + sleep(3)).
La contrainte parallel=1 vise les clients externes partageant le même Ollama.

### Symptôme du dépassement de contexte (num_ctx insuffisant)

```
WARNING [strada.ai_json] safe_json_field: expected list, got dict
time=... level=WARN source=runner.go msg="truncating input prompt" limit=8192 prompt=14635
```

Conséquence : 0 signaux extraits, 0 Evidence Links, run à 100% mais vide.
`safe_json_field` coerce maintenant dict→list comme filet de sécurité mais
la vraie correction est `num_ctx=8192`.

### Documents à gros passages

Si un document DOCX produit 1 seul passage pour 36 Ko (cas observé Petronor),
le prompt peut dépasser 16K tokens même avec num_ctx=8192. Dans ce cas,
STRADA tronque côté client (75% début + 20% fin du user_text) avant envoi
et loggue un WARNING. Re-parser le document avec une taille de passage plus
petite est la solution pérenne.

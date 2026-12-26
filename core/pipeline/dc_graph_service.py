"""
dc_graph_service.py — ARCH-01 (closed April 2026): DC-DC taxonomy as NetworkX DiGraph.

Replaces the flat dc_neighbors dict + manual depth-limited iteration in
passage_enrichment_service.py with a proper directed graph engine.

Public API
----------
    build_dc_graph(db) -> DCGraph
        Load all validated DCDOMEdge rows into a NetworkX DiGraph.
        Call once per corpus run; the result is immutable.

    DCGraph.get_upstream(dc_id, depth) -> list[dict]
        All DCs that feed INTO dc_id up to `depth` hops.

    DCGraph.get_downstream(dc_id, depth) -> list[dict]
        All DCs that dc_id feeds INTO up to `depth` hops.

    DCGraph.get_subgraph(center_ids, depth, max_relations) -> list[dict]
        Full neighbourhood (upstream + downstream) centred on a set of DCs.
        Returns list[RelationDict] compatible with DCSubgraph.relations.

    DCGraph.shortest_path(src_id, tgt_id) -> list[str] | None
        Shortest directed path between two DCs (None if unreachable).

    DCGraph.has_cycle() -> bool
        True if the graph contains at least one directed cycle.

    DCGraph.node_count / DCGraph.edge_count — graph size metrics.

RelationDict schema (same as the old dc_neighbors format for drop-in compat):
    {
        "from_dc":       str,
        "to_dc":         str,
        "relation_type": str,   # feeds / depends_on / conditions / enabled_by / ...
        "weight":        int,   # 1–5 (enabled_by: contribution %, 1–100)
        "direction":     str,   # "downstream" | "upstream"
    }
"""

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger("strada.dc_graph")

CONTRIBUTION_THRESHOLD = 60      # enabler contributions (%) below this stay out of the graph

# Lazy import — networkx is only needed at corpus-run time.
# This avoids an import-time dependency failure if networkx is missing.
def _nx():
    import networkx as nx  # noqa: PLC0415
    return nx


# ---------------------------------------------------------------------------
# Weight label helper (shared with passage_enrichment_service prompt rendering)
# ---------------------------------------------------------------------------

_WEIGHT_LABELS = {5: "critical", 4: "strong", 3: "moderate", 2: "weak", 1: "minimal"}


def weight_label(w: int) -> str:
    return _WEIGHT_LABELS.get(w, "moderate")


# ---------------------------------------------------------------------------
# DCGraph — the NetworkX wrapper
# ---------------------------------------------------------------------------

@dataclass
class DCGraph:
    """
    Immutable in-memory representation of the DC-DC dependency graph.

    Internally stores a NetworkX DiGraph where:
      - Nodes  : DC anchor IDs (strings, e.g. "DC-DQ")
      - Edges  : directed from source → target with attrs
                   relation_type, weight, direction

    The graph is built once per corpus run (build_dc_graph()) and shared
    across all passage enrichment calls — zero DB round-trips at passage time.
    """
    _graph: object = field(repr=False)  # nx.DiGraph, typed as object for lazy import

    # ------------------------------------------------------------------
    # Size metrics
    # ------------------------------------------------------------------

    @property
    def node_count(self) -> int:
        return self._graph.number_of_nodes()

    @property
    def edge_count(self) -> int:
        return self._graph.number_of_edges()

    # ------------------------------------------------------------------
    # Traversal — downstream (source → target direction)
    # ------------------------------------------------------------------

    def get_downstream(self, dc_id: str, depth: int = 2) -> list[dict]:
        """
        Return all nodes reachable FROM dc_id up to `depth` hops,
        with full edge metadata.
        """
        nx = _nx()
        if dc_id not in self._graph:
            return []

        results: list[dict] = []
        visited: set[tuple] = set()

        def _traverse(node: str, current_depth: int):
            if current_depth > depth:
                return
            for _, tgt, data in self._graph.out_edges(node, data=True):
                key = (node, tgt, data.get("relation_type", ""))
                if key in visited:
                    continue
                visited.add(key)
                results.append({
                    "from_dc":       node,
                    "to_dc":         tgt,
                    "relation_type": data.get("relation_type", "depends_on"),
                    "weight":        data.get("weight", 3),
                    "direction":     "downstream",
                })
                _traverse(tgt, current_depth + 1)

        _traverse(dc_id, 1)
        return results

    # ------------------------------------------------------------------
    # Traversal — upstream (who feeds INTO dc_id)
    # ------------------------------------------------------------------

    def get_upstream(self, dc_id: str, depth: int = 2) -> list[dict]:
        """
        Return all nodes that have a directed path TO dc_id up to `depth` hops.
        """
        if dc_id not in self._graph:
            return []

        results: list[dict] = []
        visited: set[tuple] = set()

        def _traverse(node: str, current_depth: int):
            if current_depth > depth:
                return
            for src, _, data in self._graph.in_edges(node, data=True):
                key = (src, node, data.get("relation_type", ""))
                if key in visited:
                    continue
                visited.add(key)
                results.append({
                    "from_dc":       src,
                    "to_dc":         node,
                    "relation_type": data.get("relation_type", "depends_on"),
                    "weight":        data.get("weight", 3),
                    "direction":     "upstream",
                })
                _traverse(src, current_depth + 1)

        _traverse(dc_id, 1)
        return results

    # ------------------------------------------------------------------
    # Full neighbourhood subgraph centred on a set of DCs
    # ------------------------------------------------------------------

    def get_subgraph(
        self,
        center_ids: list[str],
        depth: int = 2,
        max_relations: int = 20,
    ) -> list[dict]:
        """
        Build upstream + downstream neighbourhood for a set of anchor DCs.

        Returns list[RelationDict] compatible with DCSubgraph.relations.
        Results are capped at max_relations for prompt brevity.
        """
        if not center_ids:
            return []

        relations: list[dict] = []
        seen: set[tuple] = set()

        def _add(rel: dict):
            key = (rel["from_dc"], rel["to_dc"], rel["relation_type"])
            if key not in seen and len(relations) < max_relations:
                seen.add(key)
                relations.append(rel)

        for dc_id in center_ids:
            for r in self.get_downstream(dc_id, depth=depth):
                _add(r)
            if len(relations) >= max_relations:
                break

        if len(relations) < max_relations:
            for dc_id in center_ids:
                for r in self.get_upstream(dc_id, depth=depth):
                    # Skip if the upstream source is itself a center DC
                    # (already covered by downstream traversal)
                    if r["from_dc"] not in center_ids:
                        _add(r)
                if len(relations) >= max_relations:
                    break

        return relations

    # ------------------------------------------------------------------
    # Shortest path
    # ------------------------------------------------------------------

    def shortest_path(self, src_id: str, tgt_id: str) -> Optional[list[str]]:
        """
        Shortest directed path from src_id to tgt_id.
        Returns None if no path exists or nodes are absent.
        """
        nx = _nx()
        if src_id not in self._graph or tgt_id not in self._graph:
            return None
        try:
            return nx.shortest_path(self._graph, src_id, tgt_id)
        except nx.NetworkXNoPath:
            return None

    # ------------------------------------------------------------------
    # Cycle detection
    # ------------------------------------------------------------------

    def has_cycle(self) -> bool:
        """True if the graph contains at least one directed cycle."""
        nx = _nx()
        try:
            nx.find_cycle(self._graph)
            return True
        except nx.NetworkXNoCycle:
            return False

    # ------------------------------------------------------------------
    # Compatibility shim — flat dc_neighbors dict for legacy callers
    # ------------------------------------------------------------------

    def to_dc_neighbors(self) -> dict:
        """
        Export the graph as the legacy dc_neighbors dict format.

        Shape: {source_dc_id: [{target_dc_id, relation_type, weight, direction}, ...]}

        Used for backward compatibility with code that still references
        OUIndex.dc_neighbors directly.
        """
        result: dict = {}
        for src, tgt, data in self._graph.edges(data=True):
            result.setdefault(src, []).append({
                "target_dc_id":  tgt,
                "relation_type": data.get("relation_type", "depends_on"),
                "weight":        data.get("weight", 3),
                "direction":     data.get("direction", "unidirectional"),
            })
            if data.get("direction") == "bidirectional":
                result.setdefault(tgt, []).append({
                    "target_dc_id":  src,
                    "relation_type": data.get("relation_type", "depends_on"),
                    "weight":        data.get("weight", 3),
                    "direction":     "bidirectional",
                })
        return result

    def __repr__(self) -> str:
        return (
            f"<DCGraph nodes={self.node_count} edges={self.edge_count}"
            f" cycles={'yes' if self.has_cycle() else 'no'}>"
        )


# ---------------------------------------------------------------------------
# Factory — build from DB
# ---------------------------------------------------------------------------

def build_dc_graph(db, project_id: Optional[int] = None) -> DCGraph:
    """
    Build the DC-DC graph. An edge u → v always means "v relies on u": upstream is what a DC
    needs, downstream what needs it.

    - With ``project_id``: the relations in force for the project (taxonomy layer from the DOM
      OWL, minus/plus the project's refinements) — ``relations_service.effective``.
    - Without: the taxonomy layer only (validated relations).

    Orientation goes through ``relations_service.reliance``: for ``depends_on`` the dependent DC is
    the *source* of the relation, so the edge is target → source. Reading every relation as
    source → target (the behaviour until v0.66.5) inverted upstream and downstream for
    ``depends_on``. Influence (``improves``) and contribution (``enabled_by``) edges are drawn
    source → target; substitution is not a dependency and is left out.

    Never raises — returns an empty DCGraph on failure so the corpus run can continue (degraded mode).
    """
    nx = _nx()
    G = nx.DiGraph()

    try:
        from packages.readiness.services import relations_service as rs  # noqa: PLC0415

        if project_id is not None:
            rels = rs.effective(db, project_id)
        else:
            from core.models import DCDOMEdge  # noqa: PLC0415
            rels = [{"source": e.source_dc_id, "target": e.target_dc_id,
                     "type": e.relation_type or "depends_on",
                     "layer": rs.LAYERS.get(e.relation_type or "depends_on", "influence"),
                     "direction": e.direction or "unidirectional", "weight": e.weight or 3}
                    for e in db.query(DCDOMEdge).filter(DCDOMEdge.status == "validated").all()]

        for r in rels:
            weight = r.get("weight") or 3
            if r["layer"] == "contribution":
                if weight < CONTRIBUTION_THRESHOLD:
                    continue                      # only strong contributions shape the graph
                weight = max(1, min(5, -(-weight // 20)))   # % -> 1-5, like the other layers
            r = dict(r, weight=weight)
            pairs = rs.reliance(r)
            if not pairs and r["layer"] in ("influence", "contribution"):
                pairs = [(r["source"], r["target"])]
                if r.get("direction") == "bidirectional":
                    pairs.append((r["target"], r["source"]))
            for up, down in pairs:
                prev = G.get_edge_data(up, down)
                if prev and prev.get("weight", 0) >= (r.get("weight") or 0):
                    continue                      # keep the strongest relation between two DCs
                G.add_edge(up, down, relation_type=r["type"], weight=r.get("weight") or 3,
                           layer=r["layer"], direction=r.get("direction") or "unidirectional")

        logger.info("build_dc_graph: loaded %d nodes, %d edges (%d relations%s)",
                    G.number_of_nodes(), G.number_of_edges(), len(rels),
                    f", project {project_id}" if project_id is not None else ", taxonomy layer")
    except Exception as exc:
        logger.warning("build_dc_graph failed (degraded mode — empty graph): %s", exc)
        G = nx.DiGraph()

    return DCGraph(_graph=G)


# ---------------------------------------------------------------------------
# Convenience: empty graph sentinel (used in tests and fallback paths)
# ---------------------------------------------------------------------------

def empty_dc_graph() -> DCGraph:
    """Return an empty DCGraph — used as a fallback when no edges exist."""
    nx = _nx()
    return DCGraph(_graph=nx.DiGraph())

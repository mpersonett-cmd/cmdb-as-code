"""Render the dependency graph as Mermaid, Graphviz DOT or JSON.

All output is deterministic: nodes, subgraphs and edges are sorted, so the same inventory
always renders byte-for-byte the same text (important for ``cmdb docs --check``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any

from .model import Component, Edge, Inventory

ASYNC_EDGE_TYPES = frozenset({"publishes", "consumes", "deploys", "runs_on"})

_MERMAID_SHAPES: dict[str, tuple[str, str]] = {
    "service": ("[", "]"),
    "database": ("[(", ")]"),
    "cache": ("([", "])"),
    "bucket": ("[/", "\\]"),
    "queue": (">", "]"),
    "external": ("{{", "}}"),
    "cluster": ("((", "))"),
    "pipeline": ("[/", "/]"),
}

_DOT_SHAPES: dict[str, str] = {
    "service": "box",
    "database": "cylinder",
    "cache": "cylinder",
    "bucket": "folder",
    "queue": "cds",
    "external": "hexagon",
    "cluster": "doublecircle",
    "pipeline": "parallelogram",
}


@dataclass(frozen=True)
class View:
    """The nodes and edges to draw. ``focus`` nodes are drawn normally, others as context."""

    nodes: list[Component]
    edges: list[Edge]
    focus: frozenset[str]


def select(
    inventory: Inventory,
    *,
    system: str | None = None,
    edge_types: Collection[str] | None = None,
) -> View:
    """Pick what to draw: everything, or one system plus its direct neighbours."""
    edges = [e for e in inventory.edges if edge_types is None or e.type in edge_types]
    components = [c for c in inventory.sorted_components() if not c.is_team]
    if system is None:
        return View(components, sorted(edges), frozenset(c.id for c in components))
    focus = {c.id for c in components if c.system == system}
    edges = [e for e in edges if e.source in focus or e.target in focus]
    shown = focus | {e.source for e in edges} | {e.target for e in edges}
    return View(
        [c for c in components if c.id in shown],
        sorted(edges),
        frozenset(focus),
    )


# --------------------------------------------------------------------------- Mermaid


def mermaid_escape(text: str) -> str:
    """Escape text for a quoted Mermaid label using numeric entity codes."""
    out = text.replace("#", "#35;")
    for char, code in (('"', "#34;"), ("<", "#60;"), (">", "#62;"), ("|", "#124;")):
        out = out.replace(char, code)
    return re.sub(r"\s+", " ", out).strip()


def mermaid_ids(keys: Iterable[str], prefix: str) -> dict[str, str]:
    """Stable, collision-free Mermaid identifiers. Prefixed so they never hit keywords."""
    ids: dict[str, str] = {}
    used: set[str] = set()
    for key in sorted(set(keys)):
        base = prefix + re.sub(r"[^A-Za-z0-9]", "_", key.replace("/", "__"))
        candidate, n = base, 2
        while candidate in used:
            candidate, n = f"{base}_{n}", n + 1
        used.add(candidate)
        ids[key] = candidate
    return ids


def render_mermaid(view: View, *, direction: str = "LR") -> str:
    node_ids = mermaid_ids((c.id for c in view.nodes), "n_")
    system_ids = mermaid_ids((c.system for c in view.nodes), "s_")
    lines = [f"flowchart {direction}"]
    by_system: dict[str, list[Component]] = {}
    for comp in view.nodes:
        by_system.setdefault(comp.system, []).append(comp)
    for system in sorted(by_system):
        lines.append(f'  subgraph {system_ids[system]}["{mermaid_escape(system)}"]')
        for comp in by_system[system]:
            left, right = _MERMAID_SHAPES.get(comp.kind, ("[", "]"))
            label = mermaid_escape(comp.name)
            lines.append(f'    {node_ids[comp.id]}{left}"{label}"{right}')
        lines.append("  end")
    for edge in view.edges:
        arrow = "-.->" if edge.type in ASYNC_EDGE_TYPES else "-->"
        label = mermaid_escape(edge.type)
        lines.append(f"  {node_ids[edge.source]} {arrow}|{label}| {node_ids[edge.target]}")
    tier1 = [node_ids[c.id] for c in view.nodes if c.tier == 1 and c.id in view.focus]
    context = [node_ids[c.id] for c in view.nodes if c.id not in view.focus]
    if tier1:
        lines.append("  classDef tier1 stroke-width:3px")
        lines.append(f"  class {','.join(tier1)} tier1")
    if context:
        lines.append("  classDef context stroke-dasharray:4 3,opacity:0.7")
        lines.append(f"  class {','.join(context)} context")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- DOT


def dot_quote(text: str) -> str:
    """Quote a string as a DOT ID, escaping backslashes, quotes and newlines."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def render_dot(view: View, *, name: str = "cmdb") -> str:
    lines = [
        f"digraph {dot_quote(name)} {{",
        "  rankdir=LR;",
        '  node [fontname="Helvetica", fontsize=11];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    by_system: dict[str, list[Component]] = {}
    for comp in view.nodes:
        by_system.setdefault(comp.system, []).append(comp)
    for system in sorted(by_system):
        lines.append(f"  subgraph {dot_quote('cluster_' + system)} {{")
        lines.append(f"    label={dot_quote(system)};")
        for comp in by_system[system]:
            attrs = [f"label={dot_quote(comp.name)}", f"shape={_DOT_SHAPES.get(comp.kind, 'box')}"]
            if comp.tier == 1 and comp.id in view.focus:
                attrs.append("penwidth=2.5")
            if comp.id not in view.focus:
                attrs.append("style=dashed")
            lines.append(f"    {dot_quote(comp.id)} [{', '.join(attrs)}];")
        lines.append("  }")
    for edge in view.edges:
        attrs = [f"label={dot_quote(edge.type)}"]
        if edge.type in ASYNC_EDGE_TYPES:
            attrs.append("style=dashed")
        lines.append(
            f"  {dot_quote(edge.source)} -> {dot_quote(edge.target)} [{', '.join(attrs)}];"
        )
    lines.append("}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- JSON


def graph_dict(view: View, inventory: Inventory) -> dict[str, Any]:
    return {
        "nodes": [
            {
                "id": c.id,
                "name": c.name,
                "system": c.system,
                "kind": c.kind,
                "tier": c.tier,
                "owner": inventory.owners.get(c.id),
                "data_classification": c.data_classification,
                "context": c.id not in view.focus,
            }
            for c in view.nodes
        ],
        "edges": [
            {"source": e.source, "target": e.target, "type": e.type, "description": e.description}
            for e in view.edges
        ],
    }


def render_json(view: View, inventory: Inventory) -> str:
    return json.dumps(graph_dict(view, inventory), indent=2) + "\n"

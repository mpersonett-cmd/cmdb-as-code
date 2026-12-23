"""Blast radius (impact), transitive dependencies and summary reports."""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from .graph import Reach, build_graph
from .model import TRAVERSAL_EDGE_TYPES, Component, Inventory


class ComponentNotFound(Exception):
    """A component reference given by the user did not resolve to exactly one component."""


def find_component(inventory: Inventory, ref: str) -> Component:
    """Resolve ``name`` or ``system/name`` given on the command line."""
    if ref in inventory.components:
        return inventory.components[ref]
    matches = [c for c in inventory.sorted_components() if c.name == ref]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        close = sorted(c.id for c in inventory.components.values() if ref in c.id)[:5]
        hint = f"; did you mean {', '.join(close)}?" if close else ""
        raise ComponentNotFound(f"no component named '{ref}'{hint}")
    ids = ", ".join(c.id for c in matches)
    raise ComponentNotFound(f"'{ref}' is ambiguous; use one of: {ids}")


@dataclass(frozen=True)
class Affected:
    component: Component
    reach: Reach
    owner: str


@dataclass(frozen=True)
class OwnerToNotify:
    team: str
    chat: str | None
    oncall: str | None
    components: tuple[str, ...]
    highest_tier: int | None


@dataclass(frozen=True)
class Traversal:
    root: Component
    direction: str  # "impact" or "deps"
    edge_types: tuple[str, ...]
    affected: list[Affected]
    owners: list[OwnerToNotify]

    @property
    def direct(self) -> list[Affected]:
        return [a for a in self.affected if a.reach.hops == 1]

    def by_tier(self) -> list[tuple[int | None, list[Affected]]]:
        """Affected components grouped by tier: 1, 2, 3, 4, then untiered."""
        groups: dict[int | None, list[Affected]] = {}
        for item in self.affected:
            groups.setdefault(item.component.tier, []).append(item)
        order = sorted(groups, key=lambda t: (t is None, t or 0))
        return [(tier, groups[tier]) for tier in order]

    def to_dict(self, inventory: Inventory) -> dict[str, Any]:
        return {
            "component": self.root.id,
            "kind": self.root.kind,
            "tier": self.root.tier,
            "owner": inventory.owners.get(self.root.id),
            "direction": self.direction,
            "edge_types": list(self.edge_types),
            "count": len(self.affected),
            "direct_count": len(self.direct),
            "by_tier": {
                str(tier) if tier is not None else "untiered": [
                    {
                        "id": a.component.id,
                        "kind": a.component.kind,
                        "owner": inventory.owners.get(a.component.id),
                        "hops": a.reach.hops,
                        "via": list(a.reach.path),
                        "edge_type": a.reach.edge_type,
                    }
                    for a in items
                ]
                for tier, items in self.by_tier()
            },
            "owners_to_notify": [
                {
                    "team": o.team,
                    "chat": o.chat,
                    "oncall": o.oncall,
                    "highest_tier": o.highest_tier,
                    "components": list(o.components),
                }
                for o in self.owners
            ],
        }


def _traverse(
    inventory: Inventory,
    component: Component,
    direction: str,
    edge_types: Collection[str] | None,
) -> Traversal:
    if component.is_team:
        raise ComponentNotFound(f"'{component.id}' is a team; teams are not part of the graph")
    types = tuple(edge_types) if edge_types else TRAVERSAL_EDGE_TYPES
    graph = build_graph(inventory)
    reaches = (
        graph.dependents(component.id, types)
        if direction == "impact"
        else graph.dependencies(component.id, types)
    )
    affected = [
        Affected(inventory.components[r.node], r, inventory.owner_name(r.node)) for r in reaches
    ]
    affected.sort(key=lambda a: (a.component.tier or 99, a.reach.hops, a.component.id))

    per_team: dict[str, list[Component]] = {}
    for item in affected:
        team_id = inventory.owners.get(item.component.id)
        if team_id:
            per_team.setdefault(team_id, []).append(item.component)
    owners = []
    for team_id, comps in per_team.items():
        team = inventory.components[team_id]
        tiers = [c.tier for c in comps if c.tier is not None]
        owners.append(
            OwnerToNotify(
                team=team.name,
                chat=team.contacts.get("chat"),
                oncall=team.contacts.get("oncall"),
                components=tuple(sorted(c.id for c in comps)),
                highest_tier=min(tiers) if tiers else None,
            )
        )
    owners.sort(key=lambda o: (o.highest_tier or 99, -len(o.components), o.team))
    return Traversal(component, direction, types, affected, owners)


def impact(
    inventory: Inventory, component: Component, edge_types: Collection[str] | None = None
) -> Traversal:
    """Everything that transitively depends on ``component``."""
    return _traverse(inventory, component, "impact", edge_types)


def dependencies(
    inventory: Inventory, component: Component, edge_types: Collection[str] | None = None
) -> Traversal:
    """Everything ``component`` transitively depends on."""
    return _traverse(inventory, component, "deps", edge_types)


# --------------------------------------------------------------------------- report


def summary(inventory: Inventory) -> dict[str, Any]:
    comps = [c for c in inventory.sorted_components() if not c.is_team]
    graph = build_graph(inventory)
    connected = {e.source for e in graph.edges} | {e.target for e in graph.edges}

    def count(values: list[str]) -> dict[str, int]:
        return dict(sorted(Counter(values).items()))

    targets = {e.target for e in inventory.edges if e.type in TRAVERSAL_EDGE_TYPES}
    blast = sorted(
        ((len(graph.dependents(cid, TRAVERSAL_EDGE_TYPES)), cid) for cid in targets),
        key=lambda item: (-item[0], item[1]),
    )
    most_depended = [{"id": cid, "dependents": n} for n, cid in blast]

    return {
        "components": len(comps),
        "teams": len(inventory.teams),
        "systems": len(inventory.systems()),
        "edges": len(inventory.edges),
        "by_kind": count([c.kind for c in comps]),
        "by_system": count([c.system for c in comps]),
        "by_owner": count([inventory.owner_name(c.id) for c in comps]),
        "by_tier": count([f"tier-{c.tier}" if c.tier else "untiered" for c in comps]),
        "by_data_classification": count([c.data_classification or "unclassified" for c in comps]),
        "largest_blast_radius": most_depended[:5],
        "gaps": {
            "missing_owner": [c.id for c in comps if c.id not in inventory.owners],
            "missing_runbook": [
                c.id for c in comps if c.kind not in ("external",) and not c.links.get("runbook")
            ],
            "missing_tier": [c.id for c in comps if c.tier is None],
            "missing_data_classification": [
                c.id
                for c in comps
                if c.kind in ("service", "database", "queue", "bucket", "cache")
                and c.data_classification is None
            ],
            "isolated": [c.id for c in comps if c.id not in connected],
            "teams_without_oncall": [t.id for t in inventory.teams if not t.contacts.get("oncall")],
        },
    }

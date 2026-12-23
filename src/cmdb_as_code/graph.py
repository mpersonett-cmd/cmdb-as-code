"""Dependency graph: traversal (deps / impact) and cycle detection.

Edges point from the dependent to the dependency: ``checkout -> payments`` means checkout
depends on payments. ``deps`` walks edges forwards; ``impact`` walks them backwards.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from .model import Edge, Inventory


@dataclass(frozen=True)
class Reach:
    """How a node was reached during a traversal."""

    node: str
    hops: int
    path: tuple[str, ...]
    """Shortest path from the start node to ``node``, both included."""
    edge_type: str
    """Type of the last edge on that path."""


class Graph:
    """A small directed multigraph with typed edges and deterministic iteration order."""

    def __init__(self, nodes: Iterable[str], edges: Iterable[Edge]) -> None:
        self.nodes: list[str] = sorted(set(nodes))
        node_set = set(self.nodes)
        self.edges: list[Edge] = sorted(
            e for e in edges if e.source in node_set and e.target in node_set
        )
        self._out: dict[str, list[Edge]] = {n: [] for n in self.nodes}
        self._in: dict[str, list[Edge]] = {n: [] for n in self.nodes}
        for edge in self.edges:
            self._out[edge.source].append(edge)
            self._in[edge.target].append(edge)

    def __contains__(self, node: object) -> bool:
        return node in self._out

    def out_edges(self, node: str, types: Collection[str] | None = None) -> list[Edge]:
        return [e for e in self._out[node] if types is None or e.type in types]

    def in_edges(self, node: str, types: Collection[str] | None = None) -> list[Edge]:
        return [e for e in self._in[node] if types is None or e.type in types]

    def _walk(self, start: str, types: Collection[str] | None, reverse: bool) -> list[Reach]:
        if start not in self:
            raise KeyError(start)
        seen: dict[str, Reach] = {start: Reach(start, 0, (start,), "")}
        queue: deque[str] = deque([start])
        while queue:
            current = queue.popleft()
            here = seen[current]
            edges = self.in_edges(current, types) if reverse else self.out_edges(current, types)
            for edge in edges:
                nxt = edge.source if reverse else edge.target
                if nxt not in seen:
                    seen[nxt] = Reach(nxt, here.hops + 1, (*here.path, nxt), edge.type)
                    queue.append(nxt)
        del seen[start]
        return sorted(seen.values(), key=lambda r: (r.hops, r.node))

    def dependencies(self, start: str, types: Collection[str] | None = None) -> list[Reach]:
        """Everything ``start`` depends on, directly or transitively."""
        return self._walk(start, types, reverse=False)

    def dependents(self, start: str, types: Collection[str] | None = None) -> list[Reach]:
        """Everything that depends on ``start``, directly or transitively (blast radius)."""
        return self._walk(start, types, reverse=True)

    def strongly_connected_components(
        self, types: Collection[str] | None = None
    ) -> list[list[str]]:
        """Tarjan's algorithm, iterative. Returns SCCs as sorted lists, sorted by first node."""
        index_of: dict[str, int] = {}
        low: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        result: list[list[str]] = []
        counter = 0

        for root in self.nodes:
            if root in index_of:
                continue
            work: list[tuple[str, int]] = [(root, 0)]
            while work:
                node, child_i = work.pop()
                if child_i == 0:
                    index_of[node] = low[node] = counter
                    counter += 1
                    stack.append(node)
                    on_stack.add(node)
                successors = [e.target for e in self.out_edges(node, types)]
                recurse = False
                for i in range(child_i, len(successors)):
                    succ = successors[i]
                    if succ not in index_of:
                        work.append((node, i + 1))
                        work.append((succ, 0))
                        recurse = True
                        break
                    if succ in on_stack:
                        low[node] = min(low[node], index_of[succ])
                if recurse:
                    continue
                if low[node] == index_of[node]:
                    scc = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        scc.append(member)
                        if member == node:
                            break
                    result.append(sorted(scc))
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
        return sorted(result)

    def find_cycles(self, types: Collection[str] | None = None) -> list[list[str]]:
        """One concrete cycle per non-trivial SCC, as ``[a, b, ..., a]``, deterministic."""
        cycles = []
        for scc in self.strongly_connected_components(types):
            members = set(scc)
            start = scc[0]
            if len(scc) == 1 and not any(e.target == start for e in self.out_edges(start, types)):
                continue
            # BFS inside the SCC for the shortest way back to the start node.
            prev: dict[str, str] = {}
            queue: deque[str] = deque([start])
            found = None
            while queue and found is None:
                current = queue.popleft()
                for edge in self.out_edges(current, types):
                    if edge.target == start:
                        found = current
                        break
                    if edge.target in members and edge.target not in prev:
                        prev[edge.target] = current
                        queue.append(edge.target)
            assert found is not None  # an SCC with >1 node always has a cycle through start
            path = [found]
            while path[-1] != start:
                path.append(prev[path[-1]])
            path.reverse()
            cycles.append([*path, start])
        return cycles

    def subgraph(self, nodes: Iterable[str], types: Collection[str] | None = None) -> Graph:
        keep = set(nodes)
        return Graph(
            keep & set(self.nodes),
            (e for e in self.edges if types is None or e.type in types),
        )


def build_graph(inventory: Inventory) -> Graph:
    """Graph of every non-team component and its resolved edges."""
    nodes = [c.id for c in inventory.components.values() if not c.is_team]
    return Graph(nodes, inventory.edges)

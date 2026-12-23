from __future__ import annotations

import pytest

from cmdb_as_code.analysis import ComponentNotFound, dependencies, find_component, impact, summary
from cmdb_as_code.graph import Graph
from cmdb_as_code.model import Edge, Inventory


def g(*edges: tuple[str, str, str], nodes: tuple[str, ...] = ()) -> Graph:
    all_nodes = set(nodes) | {e[0] for e in edges} | {e[1] for e in edges}
    return Graph(all_nodes, [Edge(*e) for e in edges])


DIAMOND = g(
    ("web", "api", "calls"),
    ("api", "db", "reads"),
    ("api", "cache", "reads"),
    ("worker", "db", "writes"),
    ("cache", "db", "reads"),
    ("api", "queue", "publishes"),
)


def test_dependencies_are_transitive_with_shortest_paths() -> None:
    reach = {r.node: r for r in DIAMOND.dependencies("web")}
    assert set(reach) == {"api", "db", "cache", "queue"}
    assert reach["api"].hops == 1
    assert reach["db"].hops == 2
    assert reach["db"].path == ("web", "api", "db")
    assert reach["db"].edge_type == "reads"


def test_dependents_walk_edges_backwards() -> None:
    assert [r.node for r in DIAMOND.dependents("db")] == ["api", "cache", "worker", "web"]
    assert DIAMOND.dependents("web") == []


def test_edge_type_filter() -> None:
    assert [r.node for r in DIAMOND.dependents("db", {"writes"})] == ["worker"]
    assert [r.node for r in DIAMOND.dependencies("api", {"publishes"})] == ["queue"]


def test_order_is_deterministic_regardless_of_input_order() -> None:
    edges = [Edge("a", "b", "calls"), Edge("c", "b", "calls"), Edge("b", "d", "calls")]
    one = Graph(["d", "c", "b", "a"], edges)
    two = Graph(["a", "b", "c", "d"], list(reversed(edges)))
    assert one.edges == two.edges
    assert one.dependents("d") == two.dependents("d")


def test_unknown_start_node() -> None:
    with pytest.raises(KeyError):
        DIAMOND.dependents("nope")


def test_edges_to_unknown_nodes_are_dropped() -> None:
    graph = Graph(["a"], [Edge("a", "ghost", "calls")])
    assert graph.edges == []


def test_no_cycles_in_a_dag() -> None:
    assert DIAMOND.find_cycles() == []
    assert all(len(scc) == 1 for scc in DIAMOND.strongly_connected_components())


def test_finds_one_cycle_per_strongly_connected_component() -> None:
    graph = g(
        ("a", "b", "calls"),
        ("b", "c", "calls"),
        ("c", "a", "calls"),
        ("c", "d", "calls"),
        ("x", "y", "calls"),
        ("y", "x", "calls"),
        ("s", "s", "calls"),
    )
    assert graph.find_cycles() == [["a", "b", "c", "a"], ["s", "s"], ["x", "y", "x"]]
    assert ["a", "b", "c"] in graph.strongly_connected_components()


def test_cycles_respect_edge_types() -> None:
    graph = g(("a", "q", "publishes"), ("b", "q", "consumes"), ("q", "a", "calls"))
    assert graph.find_cycles({"calls"}) == []
    assert graph.find_cycles() == [["a", "q", "a"]]


def test_cycle_reported_is_the_shortest_through_the_first_node() -> None:
    graph = g(
        ("a", "b", "calls"),
        ("b", "c", "calls"),
        ("c", "d", "calls"),
        ("d", "a", "calls"),
        ("b", "a", "calls"),
    )
    assert graph.find_cycles() == [["a", "b", "a"]]


def test_large_graphs_do_not_hit_the_recursion_limit() -> None:
    n = 5000
    edges = [Edge(f"n{i:05}", f"n{i + 1:05}", "calls") for i in range(n)]
    graph = Graph([f"n{i:05}" for i in range(n + 1)], edges)
    assert graph.find_cycles() == []
    assert len(graph.dependents(f"n{n:05}")) == n
    looped = Graph(graph.nodes, [*edges, Edge(f"n{n:05}", "n00000", "calls")])
    [cycle] = looped.find_cycles()
    assert len(cycle) == n + 2


def test_subgraph() -> None:
    sub = DIAMOND.subgraph(["api", "db", "web"], {"reads"})
    assert sub.nodes == ["api", "db", "web"]
    assert sub.edges == [Edge("api", "db", "reads")]


# --------------------------------------------------------------------------- analysis


def test_impact_of_a_database(example_inventory: Inventory) -> None:
    result = impact(example_inventory, find_component(example_inventory, "payments-db"))
    assert [a.component.id for a in result.affected] == [
        "payments/payments-api",
        "storefront/checkout-api",
        "storefront/web-frontend",
    ]
    assert [o.team for o in result.owners] == ["team-storefront", "team-payments"]
    assert result.owners[0].oncall == "storefront-primary"
    assert [tier for tier, _ in result.by_tier()] == [1]


def test_impact_groups_by_tier(example_inventory: Inventory) -> None:
    result = impact(example_inventory, find_component(example_inventory, "order-events"))
    tiers = {tier: [a.component.id for a in items] for tier, items in result.by_tier()}
    assert tiers[1] == [
        "fulfillment/order-service",
        "storefront/checkout-api",
        "storefront/web-frontend",
    ]
    assert tiers[2] == ["fulfillment/warehouse-worker"]
    assert tiers[3] == ["fulfillment/notification-service"]


def test_impact_of_cluster_follows_runs_on(example_inventory: Inventory) -> None:
    cluster = find_component(example_inventory, "k8s-main")
    assert len(impact(example_inventory, cluster).affected) == 10
    assert impact(example_inventory, cluster, ["calls"]).affected == []


def test_deploys_edges_are_not_followed_by_default(example_inventory: Inventory) -> None:
    pipeline = find_component(example_inventory, "deploy-pipeline")
    assert dependencies(example_inventory, pipeline).affected == []
    assert len(dependencies(example_inventory, pipeline, ["deploys"]).affected) == 10


def test_deps_to_dict(example_inventory: Inventory) -> None:
    result = dependencies(example_inventory, find_component(example_inventory, "fraud-scorer"))
    data = result.to_dict(example_inventory)
    assert data["count"] == 2
    assert data["by_tier"]["1"][0]["id"] == "payments/fraud-models"


def test_find_component_errors(example_inventory: Inventory) -> None:
    with pytest.raises(ComponentNotFound, match="no component named 'nope'"):
        find_component(example_inventory, "nope")
    with pytest.raises(ComponentNotFound, match="did you mean"):
        find_component(example_inventory, "payments")
    team = find_component(example_inventory, "team-payments")
    with pytest.raises(ComponentNotFound, match="is a team"):
        impact(example_inventory, team)


def test_summary(example_inventory: Inventory) -> None:
    data = summary(example_inventory)
    assert data["components"] == 23
    assert data["by_tier"] == {"tier-1": 16, "tier-2": 3, "tier-3": 4}
    assert data["largest_blast_radius"][0] == {"id": "platform/k8s-main", "dependents": 10}
    assert data["gaps"]["missing_runbook"] == [
        "fulfillment/notification-service",
        "storefront/catalog-importer",
        "storefront/product-images",
    ]

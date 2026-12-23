from __future__ import annotations

import json
from pathlib import Path

from cmdb_as_code.model import Component, Edge, Inventory
from cmdb_as_code.render import (
    View,
    dot_quote,
    mermaid_escape,
    mermaid_ids,
    render_dot,
    render_json,
    render_mermaid,
    select,
)


def comp(cid: str, kind: str = "service", tier: int | None = None) -> Component:
    system, name = cid.split("/")
    return Component(
        kind=kind, name=name, system=system, file=Path(f"{cid}.yaml"), raw={}, tier=tier
    )


def test_mermaid_escape() -> None:
    assert mermaid_escape('say "hi" <b> | #1') == "say #34;hi#34; #60;b#62; #124; #35;1"
    assert mermaid_escape("multi\nline   text") == "multi line text"
    # '#' is escaped first, so entity codes are not double-escaped.
    assert mermaid_escape("#34;") == "#35;34;"


def test_mermaid_ids_are_safe_unique_and_stable() -> None:
    ids = mermaid_ids(["a/end", "a/b-c", "a/b_c", "a/b.c"], "n_")
    assert ids["a/end"] == "n_a__end"  # prefix avoids Mermaid keywords such as 'end'
    assert len(set(ids.values())) == 4
    assert ids == mermaid_ids(reversed(["a/end", "a/b-c", "a/b_c", "a/b.c"]), "n_")
    assert all(v.replace("_", "").isalnum() for v in ids.values())


def test_render_mermaid_shapes_edges_and_classes() -> None:
    view = View(
        nodes=[
            comp("web/api", tier=1),
            comp("data/db", kind="database"),
            comp("web/q", kind="queue"),
            comp("ext/pay", kind="external"),
        ],
        edges=sorted(
            [
                Edge("web/api", "data/db", "reads"),
                Edge("web/api", "web/q", "publishes"),
                Edge("web/api", "ext/pay", "calls"),
            ]
        ),
        focus=frozenset({"web/api", "web/q"}),
    )
    out = render_mermaid(view)
    assert out.startswith("flowchart LR\n")
    assert '    n_data__db[("db")]' in out
    assert '    n_web__q>"q"]' in out
    assert '    n_ext__pay{{"pay"}}' in out
    assert "  n_web__api -->|reads| n_data__db" in out
    assert "  n_web__api -.->|publishes| n_web__q" in out
    assert "  class n_web__api tier1" in out
    assert "  class n_data__db,n_ext__pay context" in out
    # Subgraphs are sorted by system name.
    assert out.index('s_data["data"]') < out.index('s_ext["ext"]') < out.index('s_web["web"]')


def test_render_mermaid_escapes_labels() -> None:
    weird = Component(kind="service", name='a"b', system="s<1>", file=Path("x"), raw={})
    out = render_mermaid(View([weird], [], frozenset({weird.id})))
    assert 'subgraph s_s_1_["s#60;1#62;"]' in out
    assert '["a#34;b"]' in out


def test_dot_quote() -> None:
    assert dot_quote('a "b" \\ c\nd') == '"a \\"b\\" \\\\ c\\nd"'


def test_render_dot() -> None:
    view = View(
        nodes=[comp("web/api", tier=1), comp("data/db", kind="database")],
        edges=[Edge("web/api", "data/db", "reads")],
        focus=frozenset({"web/api"}),
    )
    out = render_dot(view)
    assert out.startswith('digraph "cmdb" {\n')
    assert '  subgraph "cluster_data" {' in out
    assert '"web/api" [label="api", shape=box, penwidth=2.5];' in out
    assert '"data/db" [label="db", shape=cylinder, style=dashed];' in out
    assert '  "web/api" -> "data/db" [label="reads"];' in out
    assert out.endswith("}\n")


def test_select_system_includes_direct_neighbours(example_inventory: Inventory) -> None:
    view = select(example_inventory, system="payments", edge_types=["calls"])
    ids = [c.id for c in view.nodes]
    assert "storefront/checkout-api" in ids  # calls payments-api
    assert "storefront/web-frontend" not in ids  # two hops away
    assert all(e.type == "calls" for e in view.edges)
    assert "storefront/checkout-api" not in view.focus


def test_render_is_deterministic(example_inventory: Inventory) -> None:
    view = select(example_inventory)
    first = render_mermaid(view), render_dot(view), render_json(view, example_inventory)
    shuffled = Inventory(
        root=example_inventory.root,
        components=dict(reversed(list(example_inventory.components.items()))),
        edges=list(reversed(example_inventory.edges)),
        owners=example_inventory.owners,
    )
    view2 = select(shuffled)
    assert first == (render_mermaid(view2), render_dot(view2), render_json(view2, shuffled))


def test_render_json(example_inventory: Inventory) -> None:
    data = json.loads(render_json(select(example_inventory), example_inventory))
    assert len(data["nodes"]) == 23
    assert len(data["edges"]) == len(example_inventory.edges)
    node = next(n for n in data["nodes"] if n["id"] == "payments/payments-db")
    assert node == {
        "id": "payments/payments-db",
        "name": "payments-db",
        "system": "payments",
        "kind": "database",
        "tier": 1,
        "owner": "org/team-payments",
        "data_classification": "restricted",
        "context": False,
    }

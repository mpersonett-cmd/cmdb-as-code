from __future__ import annotations

from pathlib import Path

import yaml

from cmdb_as_code.loader import format_path, load_inventory, node_line, resolve_reference
from cmdb_as_code.model import Edge, Severity

from .conftest import EXAMPLES, WriteInventory, record


def test_loads_example_inventory() -> None:
    result = load_inventory(EXAMPLES / "inventory")
    assert result.issues == []
    inv = result.inventory
    assert len(inv.components) == 27
    assert len(inv.teams) == 4
    assert inv.systems() == ["fulfillment", "payments", "platform", "storefront"]
    assert Edge("storefront/checkout-api", "payments/payments-api", "calls") in inv.edges
    assert inv.owners["payments/payments-db"] == "org/team-payments"
    assert inv.edges == sorted(inv.edges)


def test_format_path() -> None:
    assert format_path(["depends_on", 1, "target"]) == "depends_on[1].target"
    assert format_path([]) == ""
    assert format_path(["links", "runbook"]) == "links.runbook"


def test_node_line_finds_deepest_existing_node() -> None:
    text = "kind: service\ndepends_on:\n  - target: a\n    type: calls\n  - target: b\n"
    node = yaml.compose(text)
    assert node_line(node, ["kind"]) == 1
    assert node_line(node, ["depends_on", 1, "target"]) == 5
    assert node_line(node, ["depends_on", 0, "type"]) == 4
    # Paths that do not exist fall back to the deepest node that does.
    assert node_line(node, ["depends_on", 9]) == 2
    assert node_line(None, ["x"]) == 0


def test_bare_reference_prefers_same_system(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        record("db", "a", kind="database"),
        record("db", "b", kind="database"),
        record("api", "a", depends_on=[{"target": "db", "type": "reads"}]),
    )
    result = load_inventory(root)
    assert result.errors == []
    assert result.inventory.edges == [Edge("a/api", "a/db", "reads")]


def test_bare_reference_unique_across_systems(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        record("db", "data", kind="database"),
        record("api", "web", depends_on=[{"target": "db", "type": "reads"}]),
    )
    assert load_inventory(root).inventory.edges == [Edge("web/api", "data/db", "reads")]


def test_ambiguous_and_unknown_references(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        record("db", "a", kind="database"),
        record("db", "b", kind="database"),
        record(
            "api",
            "c",
            depends_on=[{"target": "db", "type": "reads"}, {"target": "nope", "type": "calls"}],
        ),
    )
    messages = [(i.path, i.message) for i in load_inventory(root).errors]
    assert ("depends_on[0].target", "ambiguous reference 'db': use one of a/db, b/db") in messages
    assert ("depends_on[1].target", "unknown component 'nope'") in messages


def test_owner_must_be_a_team(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        record("db", kind="database"),
        record("api", owner="db"),
        record("worker", owner="team-ghost"),
    )
    errors = {(Path(i.file).name, i.message) for i in load_inventory(root).errors}
    assert ("api.yaml", "owner 'db' is a database, not a team") in errors
    assert ("worker.yaml", "unknown team 'team-ghost'") in errors


def test_cannot_depend_on_self_or_team(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        record(
            "api",
            depends_on=[
                {"target": "api", "type": "calls"},
                {"target": "org/team-a", "type": "calls"},
            ],
        )
    )
    messages = sorted(i.message for i in load_inventory(root).errors)
    assert messages == [
        "'org/team-a' is a team; use 'owner' to link teams",
        "a component cannot depend on itself",
    ]


def test_duplicate_edge_is_a_warning(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        record("db", kind="database"),
        record(
            "api", depends_on=[{"target": "db", "type": "reads"}, {"target": "db", "type": "reads"}]
        ),
    )
    result = load_inventory(root)
    assert result.errors == []
    [warning] = result.warnings
    assert (warning.rule, warning.path) == ("duplicate-edge", "depends_on[1]")
    assert len(result.inventory.edges) == 1


def test_file_must_match_system_and_name(write_inventory: WriteInventory) -> None:
    root = write_inventory(raw={"app/wrong.yaml": "kind: service\nname: api\nsystem: app\n"})
    [err] = [i for i in load_inventory(root).errors if i.rule == "file-location"]
    assert "must live at app/api.yaml (found app/wrong.yaml)" in err.message


def test_yaml_problems_are_reported_with_lines(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        raw={
            "app/broken.yaml": "kind: service\nname: broken\n  system: [app\n",
            "app/list.yaml": "- kind: service\n",
            "app/multi.yaml": "kind: service\n---\nkind: service\n",
            "app/dupe.yaml": "kind: service\nname: dupe\nsystem: app\nname: dupe\n",
            "app/empty.yaml": "",
        }
    )
    issues = {Path(i.file).name: i for i in load_inventory(root).issues if i.rule == "yaml"}
    assert issues["broken.yaml"].line == 3
    assert issues["broken.yaml"].message.startswith("invalid YAML")
    assert issues["list.yaml"].message == "a record must be a YAML mapping"
    assert "found 2" in issues["multi.yaml"].message
    assert issues["dupe.yaml"].line == 4
    assert issues["dupe.yaml"].path == "name"
    assert "found 0" in issues["empty.yaml"].message


def test_hidden_directories_are_skipped(write_inventory: WriteInventory) -> None:
    root = write_inventory(raw={".git/config.yaml": "not: [valid"})
    assert load_inventory(root).issues == []


def test_missing_path() -> None:
    result = load_inventory(Path("/definitely/not/here"))
    assert [i.message for i in result.errors] == ["path does not exist"]


def test_single_file_gets_schema_checks_only(write_inventory: WriteInventory) -> None:
    root = write_inventory(record("api", depends_on=[{"target": "elsewhere", "type": "calls"}]))
    result = load_inventory(root / "app" / "api.yaml")
    assert list(result.inventory.components) == ["app/api"]
    assert result.issues == []  # the reference is not checked without the rest of the tree
    root = write_inventory(record("bad", tier=0))
    assert [i.rule for i in load_inventory(root / "app" / "bad.yaml").issues] == ["schema"]


def test_resolve_reference_exact() -> None:
    assert resolve_reference("x/y", "a", {}, {}) == (None, "unknown component 'x/y'")


def test_issue_format() -> None:
    from cmdb_as_code.model import Issue

    issue = Issue("a.yaml", 3, Severity.ERROR, "schema", "tier", "bad")
    assert issue.format() == "a.yaml:3: error [schema] tier: bad"
    assert Issue("a.yaml", 0, Severity.WARNING, "r", "", "m").format() == "a.yaml: warning [r] m"

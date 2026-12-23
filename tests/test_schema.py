from __future__ import annotations

from typing import Any

import jsonschema
import pytest

from cmdb_as_code.loader import load_inventory, load_schema, schema_text

from .conftest import REPO, WriteInventory, record


def test_schema_is_valid_draft_2020_12() -> None:
    jsonschema.Draft202012Validator.check_schema(load_schema())


def test_top_level_schema_copy_is_in_sync() -> None:
    """schema/component.schema.json is the editor-facing copy of the packaged schema."""
    top_level = (REPO / "schema" / "component.schema.json").read_text(encoding="utf-8")
    assert top_level == schema_text(), "run: cmdb schema > schema/component.schema.json"


def schema_errors(write_inventory: WriteInventory, rec: dict[str, Any]) -> list[tuple[str, str]]:
    root = write_inventory(rec)
    return [(i.path, i.message) for i in load_inventory(root).issues if i.rule == "schema"]


def test_minimal_record_is_valid(write_inventory: WriteInventory) -> None:
    assert schema_errors(write_inventory, record("api")) == []


@pytest.mark.parametrize(
    ("fields", "path", "fragment"),
    [
        ({"kind": "server"}, "kind", "is not one of"),
        ({"tier": 0}, "tier", "less than the minimum"),
        ({"data_classification": "secret"}, "data_classification", "is not one of"),
        ({"ownr": "team-a"}, "", "unknown field(s) ('ownr' was unexpected)"),
        ({"depends_on": [{"target": "db", "type": "uses"}]}, "depends_on[0].type", "is not one"),
        ({"depends_on": [{"target": "db"}]}, "depends_on[0]", "'type' is a required property"),
        ({"links": {"runbook": "wiki/page"}}, "links.runbook", "does not match"),
        ({"environments": ["prod", "prod"]}, "environments", "non-unique"),
        ({"vendor": "Acme"}, "", "field(s) vendor not allowed on a 'service' record"),
        (
            {"runtime": {"kubernetes": {"namespace": "x", "kind": "Pod"}}},
            "runtime.kubernetes.kind",
            "is not one of",
        ),
        (
            {
                "runtime": {
                    "kubernetes": {"namespace": "x", "kind": "Deployment", "image": "app:latest"}
                }
            },
            "runtime.kubernetes.image",
            "does not match",
        ),
        (
            {"runtime": {"terraform": {"address": "not an address"}}},
            "runtime.terraform.address",
            "",
        ),
    ],
)
def test_bad_fields(
    write_inventory: WriteInventory, fields: dict[str, Any], path: str, fragment: str
) -> None:
    errors = schema_errors(write_inventory, record("api", **fields))
    assert any(p == path and fragment in m for p, m in errors), errors


def test_name_pattern(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        raw={"app/Bad_Name.yaml": "kind: service\nname: Bad_Name\nsystem: app\n"}
    )
    [issue] = [i for i in load_inventory(root).issues if i.rule == "schema"]
    assert issue.path == "name"
    assert issue.line == 2


def test_team_cannot_have_owner_or_dependencies(write_inventory: WriteInventory) -> None:
    team = {"kind": "team", "name": "team-b", "system": "org", "owner": "team-a"}
    errors = schema_errors(write_inventory, team)
    assert errors == [("", "field(s) owner not allowed on a 'team' record")]


def test_external_cannot_have_runtime(write_inventory: WriteInventory) -> None:
    ext = record("vendor", kind="external", runtime={"terraform": {"address": "aws_s3_bucket.b"}})
    errors = schema_errors(write_inventory, ext)
    assert errors == [("", "field(s) runtime not allowed on a 'external' record")]


def test_schema_error_skips_semantic_load(write_inventory: WriteInventory) -> None:
    root = write_inventory(record("api", tier=9))
    result = load_inventory(root)
    assert "app/api" not in result.inventory.components

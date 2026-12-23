from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from cmdb_as_code.config import Config, load_config
from cmdb_as_code.loader import LoadResult
from cmdb_as_code.model import Inventory
from cmdb_as_code.rules import validate

REPO = Path(__file__).resolve().parent.parent
EXAMPLES = REPO / "examples"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOLDEN = Path(__file__).resolve().parent / "golden"


@pytest.fixture
def default_config(tmp_path: Path) -> Config:
    """Built-in defaults (no cmdb.config.yaml above tmp_path)."""
    return load_config(None, search_from=tmp_path)


@pytest.fixture
def example_config() -> Config:
    return load_config(REPO / "cmdb.config.yaml")


@pytest.fixture
def example_inventory(example_config: Config) -> Inventory:
    result = validate(EXAMPLES / "inventory", example_config)
    assert result.errors == []
    return result.inventory


TEAM = {"kind": "team", "name": "team-a", "system": "org", "contacts": {"oncall": "a-primary"}}


def record(name: str, system: str = "app", kind: str = "service", **fields: Any) -> dict[str, Any]:
    """A minimal valid record that passes every default rule."""
    base: dict[str, Any] = {"kind": kind, "name": name, "system": system}
    if kind != "team":
        base["owner"] = "team-a"
        if kind not in ("pipeline",):
            base["tier"] = 2
        if kind in ("service", "database", "queue", "bucket", "cache"):
            base["data_classification"] = "internal"
    base.update(fields)
    return {k: v for k, v in base.items() if v is not None}


WriteInventory = Callable[..., Path]


@pytest.fixture
def write_inventory(tmp_path: Path) -> WriteInventory:
    """Write records to tmp_path/inventory/<system>/<name>.yaml; a default team is included."""

    def _write(
        *records: dict[str, Any], team: bool = True, raw: dict[str, str] | None = None
    ) -> Path:
        root = tmp_path / "inventory"
        all_records = [TEAM, *records] if team else list(records)
        for rec in all_records:
            path = root / rec["system"] / f"{rec['name']}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(yaml.safe_dump(rec, sort_keys=False), encoding="utf-8")
        for rel, text in (raw or {}).items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return root

    return _write


def rules_hit(result: LoadResult) -> list[str]:
    return sorted({i.rule for i in result.issues})

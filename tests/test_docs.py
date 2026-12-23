"""Golden tests for ``cmdb docs``.

To accept intended output changes, regenerate the goldens and review the diff:

    UPDATE_GOLDEN=1 pytest tests/test_docs.py
    cmdb docs            # regenerates examples/site from cmdb.config.yaml
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cmdb_as_code.config import Config, load_config
from cmdb_as_code.docs import HEADER, compare_site, md_cell, render_site, write_site
from cmdb_as_code.model import Inventory
from cmdb_as_code.rules import validate

from .conftest import EXAMPLES, FIXTURES, GOLDEN

UPDATE = os.environ.get("UPDATE_GOLDEN") == "1"


def site_for(inventory: Inventory, config: Config) -> dict[str, str]:
    return render_site(inventory, config.docs_title, config.docs_diagram_edge_types)


def test_small_inventory_matches_golden(tmp_path: Path) -> None:
    config = load_config(None, search_from=tmp_path)
    result = validate(FIXTURES / "small-inventory", config)
    assert result.errors == []
    pages = site_for(result.inventory, config)
    golden = GOLDEN / "small-site"
    if UPDATE:
        write_site(pages, golden)
    assert sorted(pages) == ["data.md", "index.md", "web.md"]
    for name, content in pages.items():
        assert content == (golden / name).read_text(encoding="utf-8"), name


def test_committed_example_site_is_up_to_date(
    example_inventory: Inventory, example_config: Config
) -> None:
    pages = site_for(example_inventory, example_config)
    if UPDATE:
        write_site(pages, EXAMPLES / "site")
    assert compare_site(pages, EXAMPLES / "site").clean, "run: cmdb docs"


def test_rendering_twice_is_identical(example_inventory: Inventory, example_config: Config) -> None:
    assert site_for(example_inventory, example_config) == site_for(
        example_inventory, example_config
    )


def test_pages_escape_markdown(tmp_path: Path) -> None:
    config = load_config(None, search_from=tmp_path)
    inventory = validate(FIXTURES / "small-inventory", config).inventory
    pages = site_for(inventory, config)
    # The team chat contains a pipe, which must not break the table.
    assert "| **team-b** | #team-b \\| ops | - |" in pages["index.md"]
    assert "reads \\| writes &lt;rows&gt;" in pages["web.md"]
    assert "&lt;angle&gt; brackets" in pages["web.md"]
    assert '{{"vendor"}}' in pages["web.md"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "-"),
        ("", "-"),
        ("a|b", "a\\|b"),
        ("x\n  y", "x y"),
        (3, "3"),
        ("a\\b", "a\\\\b"),
        ("<b>", "&lt;b&gt;"),
    ],
)
def test_md_cell(value: object, expected: str) -> None:
    assert md_cell(value) == expected


def test_compare_site_detects_changed_missing_and_stale(tmp_path: Path) -> None:
    pages = {"index.md": HEADER + "a\n", "one.md": HEADER + "b\n"}
    write_site(pages, tmp_path)
    assert compare_site(pages, tmp_path).clean

    (tmp_path / "old.md").write_text(HEADER + "old\n")
    (tmp_path / "README.md").write_text("hand-written, not generated\n")
    (tmp_path / "one.md").write_text(HEADER + "edited\n")
    diff = compare_site({**pages, "two.md": HEADER + "c\n"}, tmp_path)
    assert diff.changed == ["one.md"]
    assert diff.missing == ["two.md"]
    assert diff.stale == ["old.md"]  # README.md has no generated header, so it is left alone

    write_site(pages, tmp_path)
    assert not (tmp_path / "old.md").exists()
    assert (tmp_path / "README.md").exists()
    assert compare_site(pages, tmp_path).clean

from __future__ import annotations

import io
import json
import shutil
from pathlib import Path

import pytest

from cmdb_as_code.cli import EXIT_FINDINGS, EXIT_OK, EXIT_USAGE, main

from .conftest import EXAMPLES, FIXTURES, REPO

K8S = str(EXAMPLES / "drift" / "kubectl-get-all.json")
TFSTATE = str(EXAMPLES / "drift" / "terraform.tfstate.json")
CONFIG = str(REPO / "cmdb.config.yaml")


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(["--config", CONFIG, *argv], out=out)
    return code, out.getvalue()


def test_validate_ok() -> None:
    code, out = run("validate", str(EXAMPLES / "inventory"))
    assert code == EXIT_OK
    assert out.startswith("OK: 27 valid records")


def test_validate_uses_inventory_from_config() -> None:
    assert run("validate")[0] == EXIT_OK


def test_validate_failure_exit_code_and_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # no config here: built-in defaults
    out = io.StringIO()
    code = main(["validate", str(FIXTURES / "bad-inventory")], out=out)
    assert code == EXIT_FINDINGS
    lines = out.getvalue().splitlines()
    assert lines[-1].startswith("FAILED: 5 valid records")
    assert any(
        line.endswith(
            "shop/api.yaml:8: error [reference] depends_on[0].target: "
            "unknown component 'missing-thing'"
        )
        for line in lines
    )


def test_validate_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    main(["validate", "--format", "json", str(FIXTURES / "bad-inventory")], out=out)
    data = json.loads(out.getvalue())
    assert data["ok"] is False
    assert len(data["errors"]) == 13
    assert data["warnings"][0]["rule"] == "tier-inversion"


def test_validate_strict_fails_on_warnings(tmp_path: Path) -> None:
    root = tmp_path / "inv"
    (root / "org").mkdir(parents=True)
    (root / "app").mkdir()
    (root / "org" / "t.yaml").write_text("kind: team\nname: t\nsystem: org\n")
    (root / "app" / "a.yaml").write_text(
        "kind: service\nname: a\nsystem: app\nowner: t\ndata_classification: public\n"
    )
    cfg = tmp_path / "cmdb.config.yaml"
    cfg.write_text("inventory: inv\n")
    assert main(["--config", str(cfg), "validate"], out=io.StringIO()) == EXIT_OK
    assert main(["--config", str(cfg), "validate", "--strict"], out=io.StringIO()) == EXIT_FINDINGS


def test_validate_missing_path(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("validate", "/no/such/dir")[0] == EXIT_USAGE
    assert "path not found" in capsys.readouterr().err


def test_bad_config_is_a_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tmp_path / "cmdb.config.yaml"
    cfg.write_text("rules:\n  nope: error\n")
    assert main(["--config", str(cfg), "validate"], out=io.StringIO()) == EXIT_USAGE
    assert "unknown rule 'nope'" in capsys.readouterr().err


def test_analysis_refuses_invalid_inventory(capsys: pytest.CaptureFixture[str]) -> None:
    code, _ = run("graph", "-i", str(FIXTURES / "bad-inventory"))
    assert code == EXIT_USAGE
    assert "fix them first" in capsys.readouterr().err


@pytest.mark.parametrize("fmt", ["mermaid", "dot", "json"])
def test_graph_formats(fmt: str) -> None:
    code, out = run("graph", "--format", fmt)
    assert code == EXIT_OK
    assert out.strip()


def test_graph_unknown_system(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("graph", "--system", "nope")[0] == EXIT_USAGE
    assert "unknown system 'nope'" in capsys.readouterr().err


def test_graph_edge_type_filter() -> None:
    _, out = run("graph", "--format", "json", "--edge-type", "runs_on")
    assert {e["type"] for e in json.loads(out)["edges"]} == {"runs_on"}


def test_impact_text() -> None:
    code, out = run("impact", "payments-db")
    assert code == EXIT_OK
    assert out.splitlines()[0] == (
        "Blast radius of payments/payments-db (database, tier 1, owner team-payments)"
    )
    assert "3 components depend on it: 1 direct, 2 transitive." in out
    assert "3 hops via payments/payments-api -> storefront/checkout-api" in out
    assert "Owners to notify" in out
    assert "page: storefront-primary" in out


def test_impact_json() -> None:
    code, out = run("impact", "orders-db", "--format", "json")
    data = json.loads(out)
    assert code == EXIT_OK
    assert data["count"] == 4
    assert sorted(data["by_tier"]) == ["1", "2"]


def test_impact_nothing_depends_on_it() -> None:
    code, out = run("impact", "web-frontend")
    assert code == EXIT_OK
    assert "0 components depend on it" in out
    assert "Owners to notify" not in out


def test_impact_unknown_component(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("impact", "nope")[0] == EXIT_USAGE
    assert "no component named 'nope'" in capsys.readouterr().err


def test_deps() -> None:
    code, out = run("deps", "storefront/checkout-api")
    assert code == EXIT_OK
    assert "It depends on 12 component(s): 4 direct, 8 transitive." in out


def test_docs_check_and_write(tmp_path: Path) -> None:
    site = tmp_path / "site"
    code, out = run("docs", "--out", str(site), "--check")
    assert code == EXIT_FINDINGS
    assert "missing:" in out
    assert run("docs", "--out", str(site))[0] == EXIT_OK
    assert run("docs", "--out", str(site), "--check")[0] == EXIT_OK
    (site / "payments.md").write_text("edited")
    code, out = run("docs", "--out", str(site), "--check")
    assert code == EXIT_FINDINGS
    assert "out of date:" in out


def test_docs_check_against_committed_site() -> None:
    assert run("docs", "--check")[0] == EXIT_OK


def test_drift_exit_codes() -> None:
    code, out = run("drift", "--kubernetes", K8S, "--terraform", TFSTATE)
    assert code == EXIT_FINDINGS
    assert out.splitlines()[-1] == "Summary: 2 missing, 5 mismatched, 4 unmanaged"
    assert run("drift", "--kubernetes", K8S, "--fail-on", "")[0] == EXIT_OK
    assert run("drift", "--terraform", TFSTATE, "--fail-on", "unmanaged")[0] == EXIT_FINDINGS


def test_drift_clean_input_exits_zero(tmp_path: Path) -> None:
    empty = tmp_path / "empty.json"
    empty.write_text('{"kind": "List", "items": []}')
    code, out = run(
        "drift", "--kubernetes", str(empty), "--cluster", "other", "--fail-on", "unmanaged,mismatch"
    )
    assert code == EXIT_OK
    assert "no drift" in out


def test_drift_json() -> None:
    code, out = run("drift", "--terraform", TFSTATE, "--format", "json")
    assert code == EXIT_FINDINGS
    assert json.loads(out)["summary"]["mismatch"] == 2


def test_drift_usage_errors(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    assert run("drift")[0] == EXIT_USAGE
    assert run("drift", "--kubernetes", K8S, "--fail-on", "bogus")[0] == EXIT_USAGE
    assert run("drift", "--kubernetes", str(tmp_path / "nope.json"))[0] == EXIT_USAGE
    err = capsys.readouterr().err
    assert "give at least one of" in err
    assert "unknown categories bogus" in err
    assert "cannot read" in err


def test_report() -> None:
    code, out = run("report")
    assert code == EXIT_OK
    assert out.startswith("23 components, 4 systems, 4 teams")
    code, out = run("report", "--format", "json")
    assert json.loads(out)["gaps"]["missing_owner"] == []


def test_schema_command() -> None:
    code, out = run("schema")
    assert code == EXIT_OK
    assert json.loads(out)["title"] == "cmdb-as-code component record"


def test_argparse_errors_exit_two() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["graph", "--format", "png"])
    assert exc.value.code == EXIT_USAGE


def test_works_on_a_copy_of_the_examples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Config discovery from the current directory, as a user would run it."""
    shutil.copytree(EXAMPLES / "inventory", tmp_path / "inventory")
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    assert main(["impact", "session-cache"], out=out) == EXIT_OK
    assert "storefront/cart-api" in out.getvalue()

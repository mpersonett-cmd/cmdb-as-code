from __future__ import annotations

from pathlib import Path

import pytest

from cmdb_as_code.config import Config, ConfigError, load_config
from cmdb_as_code.model import Severity
from cmdb_as_code.rules import RULES, validate

from .conftest import EXAMPLES, FIXTURES, WriteInventory, record, rules_hit


def test_example_inventory_is_clean(example_config: Config) -> None:
    result = validate(EXAMPLES / "inventory", example_config)
    assert result.issues == []


def test_every_default_rule_has_an_implementation(default_config: Config) -> None:
    assert set(RULES) == set(default_config.rules)


def test_bad_fixture_reports_every_problem(default_config: Config) -> None:
    result = validate(FIXTURES / "bad-inventory", default_config)
    found = {(Path(i.file).name, i.rule, i.path) for i in result.issues}
    assert found == {
        ("api.yaml", "oncall-for-tier", "owner"),
        ("api.yaml", "runbook-for-tier", "tier"),
        ("api.yaml", "reference", "depends_on[0].target"),
        ("api.yaml", "edge-target-kind", "depends_on[1].type"),
        ("api.yaml", "acyclic", "depends_on[2]"),
        ("api.yaml", "tier-inversion", "depends_on[2]"),
        ("broken.yaml", "yaml", ""),
        ("db.yaml", "classification-required", ""),
        ("db.yaml", "oncall-for-tier", "owner"),
        ("db.yaml", "runbook-for-tier", "tier"),
        ("misplaced.yaml", "file-location", ""),
        ("typo.yaml", "schema", ""),
        ("typo.yaml", "schema", "tier"),
        ("worker.yaml", "reference", "owner"),
    }
    assert [i.rule for i in result.warnings] == ["tier-inversion"]
    # Issues are sorted by file then line, so output is stable.
    assert result.issues == sorted(result.issues)


def test_owner_required(write_inventory: WriteInventory, default_config: Config) -> None:
    root = write_inventory(record("api", owner=None))
    assert rules_hit(validate(root, default_config)) == ["owner-required"]


def test_tier_required_is_a_warning(
    write_inventory: WriteInventory, default_config: Config
) -> None:
    result = validate(write_inventory(record("api", tier=None)), default_config)
    assert [(i.rule, i.severity) for i in result.issues] == [("tier-required", Severity.WARNING)]


def test_tier_one_needs_oncall_and_runbook(
    write_inventory: WriteInventory, default_config: Config
) -> None:
    root = write_inventory(
        {"kind": "team", "name": "team-b", "system": "org"},
        record("api", tier=1, owner="team-b"),
        record("ok", tier=1, links={"runbook": "https://runbooks.example.com/ok"}),
    )
    issues = validate(root, default_config).issues
    assert {(i.rule, Path(i.file).stem) for i in issues} == {
        ("oncall-for-tier", "api"),
        ("runbook-for-tier", "api"),
    }


def test_max_tier_is_configurable(write_inventory: WriteInventory, tmp_path: Path) -> None:
    root = write_inventory(record("api", tier=2))
    cfg_path = tmp_path / "cmdb.config.yaml"
    cfg_path.write_text("rules:\n  runbook-for-tier: { max_tier: 2 }\n")
    assert rules_hit(validate(root, load_config(cfg_path))) == ["runbook-for-tier"]


def test_rules_can_be_turned_off(write_inventory: WriteInventory, tmp_path: Path) -> None:
    root = write_inventory(record("api", owner=None))
    cfg_path = tmp_path / "cmdb.config.yaml"
    # YAML 1.1 reads a bare `off` as false; quoted or not, both work.
    for text in ("owner-required: off", "owner-required: 'off'", "owner-required: {severity: off}"):
        cfg_path.write_text(f"rules:\n  {text}\n")
        assert validate(root, load_config(cfg_path)).issues == []


def test_rule_severity_can_be_downgraded(write_inventory: WriteInventory, tmp_path: Path) -> None:
    root = write_inventory(record("api", owner=None))
    cfg_path = tmp_path / "cmdb.config.yaml"
    cfg_path.write_text("rules:\n  owner-required: warning\n")
    result = validate(root, load_config(cfg_path))
    assert result.errors == []
    assert [i.rule for i in result.warnings] == ["owner-required"]


def test_cycles_only_over_configured_edge_types(
    write_inventory: WriteInventory, default_config: Config
) -> None:
    root = write_inventory(
        record("a", depends_on=[{"target": "b", "type": "calls"}]),
        record("b", depends_on=[{"target": "c", "type": "calls"}]),
        record("c", depends_on=[{"target": "a", "type": "calls"}]),
    )
    [issue] = validate(root, default_config).issues
    assert issue.rule == "acyclic"
    assert issue.message.endswith("app/a -> app/b -> app/c -> app/a")
    assert Path(issue.file).name == "a.yaml"


def test_async_cycles_are_allowed(write_inventory: WriteInventory, default_config: Config) -> None:
    root = write_inventory(
        record("a", depends_on=[{"target": "q", "type": "publishes"}]),
        record("q", kind="queue"),
        record(
            "b", depends_on=[{"target": "q", "type": "consumes"}, {"target": "a", "type": "calls"}]
        ),
    )
    assert validate(root, default_config).issues == []


def test_edge_target_kind(write_inventory: WriteInventory, default_config: Config) -> None:
    root = write_inventory(
        record("db", kind="database"),
        record("api", depends_on=[{"target": "db", "type": "calls"}]),
    )
    [issue] = validate(root, default_config).issues
    assert issue.rule == "edge-target-kind"
    assert "'calls' cannot target a database" in issue.message


def test_tier_inversion(write_inventory: WriteInventory, default_config: Config) -> None:
    root = write_inventory(
        record("db", kind="database", tier=3),
        record(
            "api",
            tier=2,
            depends_on=[{"target": "db", "type": "reads"}],
        ),
    )
    [issue] = validate(root, default_config).issues
    assert (issue.rule, issue.severity) == ("tier-inversion", Severity.WARNING)


def test_classification_flow(write_inventory: WriteInventory, default_config: Config) -> None:
    root = write_inventory(
        record("db", kind="database", data_classification="restricted"),
        record(
            "api", data_classification="internal", depends_on=[{"target": "db", "type": "reads"}]
        ),
        record(
            "ok", data_classification="restricted", depends_on=[{"target": "db", "type": "reads"}]
        ),
    )
    [issue] = validate(root, default_config).issues
    assert issue.rule == "classification-flow"
    assert Path(issue.file).stem == "api"


def test_environment_coverage(write_inventory: WriteInventory, default_config: Config) -> None:
    root = write_inventory(
        record("db", kind="database", environments=["production"]),
        record(
            "api",
            environments=["staging", "production"],
            depends_on=[{"target": "db", "type": "reads"}],
        ),
    )
    [issue] = validate(root, default_config).issues
    assert issue.rule == "environment-coverage"
    assert "staging" in issue.message


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("rules:\n  no-such-rule: error\n", "unknown rule 'no-such-rule'"),
        ("rules:\n  acyclic: fatal\n", "severity must be one of"),
        ("rules:\n  acyclic: { colour: red }\n", "unknown option 'colour'"),
        ("inventroy: x\n", "unknown key(s): inventroy"),
        ("drift:\n  ignore_namespaces: kube-system\n", "must be a list of strings"),
        ("- a\n", "must be a mapping"),
        ("docs:\n  output: site\n", "docs: unknown option(s): output"),
        ("rules:\n  oncall-for-tier: { max_tier: two }\n", "max_tier must be an integer"),
        ("rules:\n  acyclic: { edge_types: calls }\n", "edge_types must be a list"),
        ("rules: [\n", "invalid YAML"),
    ],
)
def test_config_errors(tmp_path: Path, text: str, fragment: str) -> None:
    path = tmp_path / "cmdb.config.yaml"
    path.write_text(text)
    with pytest.raises(ConfigError, match=fragment.replace("(", r"\(").replace(")", r"\)")):
        load_config(path)


def test_config_paths_are_relative_to_the_file(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    path = tmp_path / "sub" / "cmdb.config.yaml"
    path.write_text("inventory: inv\ndocs: { out: site }\n")
    cfg = load_config(None, search_from=tmp_path / "sub")
    assert cfg.path == path.resolve()
    assert cfg.inventory == path.resolve().parent / "inv"
    assert cfg.docs_out == path.resolve().parent / "site"


def test_edge_target_kind_allowed_map_merges(
    write_inventory: WriteInventory, tmp_path: Path
) -> None:
    root = write_inventory(
        record("db", kind="database"),
        record("api", depends_on=[{"target": "db", "type": "calls"}]),
    )
    path = tmp_path / "cmdb.config.yaml"
    path.write_text("rules:\n  edge-target-kind:\n    allowed: { calls: [service, database] }\n")
    cfg = load_config(path)
    assert validate(root, cfg).issues == []
    assert cfg.rule("edge-target-kind").options["allowed"]["reads"]  # other types kept

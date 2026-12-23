"""Configuration: ``cmdb.config.yaml`` with rule severities/options, docs and drift settings."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CONFIG_FILENAME = "cmdb.config.yaml"
SEVERITIES = ("error", "warning", "off")


class ConfigError(Exception):
    """Raised for an unreadable or invalid configuration file."""


@dataclass(frozen=True)
class RuleSetting:
    severity: str
    options: dict[str, Any]


#: Default severity and options for each configurable rule. See docs/record-format.md.
DEFAULT_RULES: dict[str, dict[str, Any]] = {
    "owner-required": {
        "severity": "error",
        "kinds": [
            "service",
            "database",
            "queue",
            "bucket",
            "cache",
            "external",
            "cluster",
            "pipeline",
        ],
    },
    "tier-required": {
        "severity": "warning",
        "kinds": ["service", "database", "queue", "bucket", "cache", "external", "cluster"],
    },
    "classification-required": {
        "severity": "error",
        "kinds": ["service", "database", "queue", "bucket", "cache"],
    },
    "oncall-for-tier": {"severity": "error", "max_tier": 1},
    "runbook-for-tier": {
        "severity": "error",
        "max_tier": 1,
        "kinds": ["service", "database", "queue", "bucket", "cache", "cluster"],
    },
    "acyclic": {"severity": "error", "edge_types": ["calls", "reads", "writes"]},
    "edge-target-kind": {
        "severity": "error",
        "allowed": {
            "calls": ["service", "external"],
            "reads": ["database", "bucket", "cache", "queue", "external"],
            "writes": ["database", "bucket", "cache", "queue", "external"],
            "publishes": ["queue", "external"],
            "consumes": ["queue", "external"],
            "deploys": ["service", "cluster", "database", "queue", "bucket", "cache"],
            "runs_on": ["cluster"],
        },
    },
    "tier-inversion": {"severity": "warning", "edge_types": ["calls", "reads", "writes"]},
    "classification-flow": {"severity": "warning", "edge_types": ["reads", "consumes"]},
    "environment-coverage": {"severity": "warning", "edge_types": ["calls", "reads", "writes"]},
}

DEFAULT_TRACKED_TERRAFORM_TYPES = [
    "aws_db_instance",
    "aws_rds_cluster",
    "aws_dynamodb_table",
    "aws_elasticache_cluster",
    "aws_elasticache_replication_group",
    "aws_s3_bucket",
    "aws_sqs_queue",
    "aws_sns_topic",
    "aws_msk_cluster",
    "aws_eks_cluster",
    "google_sql_database_instance",
    "google_storage_bucket",
    "google_pubsub_topic",
    "google_redis_instance",
    "google_container_cluster",
    "azurerm_postgresql_flexible_server",
    "azurerm_storage_account",
    "azurerm_kubernetes_cluster",
]


@dataclass
class DriftSettings:
    ignore_namespaces: list[str] = field(
        default_factory=lambda: ["kube-system", "kube-public", "kube-node-lease"]
    )
    workload_kinds: list[str] = field(
        default_factory=lambda: ["Deployment", "StatefulSet", "DaemonSet", "CronJob"]
    )
    terraform_types: list[str] = field(
        default_factory=lambda: list(DEFAULT_TRACKED_TERRAFORM_TYPES)
    )


@dataclass
class Config:
    path: Path | None
    inventory: Path
    rules: dict[str, RuleSetting]
    docs_out: Path
    docs_title: str
    docs_diagram_edge_types: list[str]
    drift: DriftSettings

    def rule(self, rule_id: str) -> RuleSetting:
        return self.rules[rule_id]


def find_config(start: Path) -> Path | None:
    """Look for cmdb.config.yaml in ``start`` and its parents."""
    start = start.resolve()
    for directory in (start, *start.parents):
        candidate = directory / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return None


def _merge_rules(raw: Any, source: str) -> dict[str, RuleSetting]:
    merged = copy.deepcopy(DEFAULT_RULES)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{source}: 'rules' must be a mapping")
    for rule_id, given in raw.items():
        if rule_id not in merged:
            known = ", ".join(sorted(merged))
            raise ConfigError(f"{source}: unknown rule '{rule_id}' (known rules: {known})")
        # YAML 1.1 reads a bare `off` as false.
        severity = "off" if given is False else given
        value = {"severity": severity} if isinstance(severity, str) else severity
        if not isinstance(value, dict):
            raise ConfigError(f"{source}: rules.{rule_id} must be a severity or a mapping")
        if value.get("severity") is False:
            value = {**value, "severity": "off"}
        for key, option in value.items():
            if key != "severity" and key not in merged[rule_id]:
                raise ConfigError(f"{source}: rules.{rule_id}: unknown option '{key}'")
            default = merged[rule_id].get(key)
            if key != "severity" and not isinstance(option, type(default)):
                names = {"int": "an integer", "list": "a list", "dict": "a mapping"}
                expected = names.get(type(default).__name__, type(default).__name__)
                raise ConfigError(f"{source}: rules.{rule_id}.{key} must be {expected}")
            if key == "allowed" and isinstance(option, dict):
                merged[rule_id]["allowed"].update(option)
            else:
                merged[rule_id][key] = option
        if merged[rule_id]["severity"] not in SEVERITIES:
            raise ConfigError(
                f"{source}: rules.{rule_id}.severity must be one of {', '.join(SEVERITIES)}"
            )
    out = {}
    for rule_id, values in merged.items():
        options = {k: v for k, v in values.items() if k != "severity"}
        out[rule_id] = RuleSetting(severity=values["severity"], options=options)
    return out


def load_config(path: Path | None = None, *, search_from: Path | None = None) -> Config:
    """Load ``path``, or search for cmdb.config.yaml upwards, or fall back to defaults."""
    if path is None:
        path = find_config(search_from or Path.cwd())
    raw: dict[str, Any] = {}
    base = Path.cwd()
    if path is not None:
        source = path.as_posix()
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigError(f"{source}: cannot read: {exc}") from exc
        except yaml.YAMLError as exc:
            raise ConfigError(f"{source}: invalid YAML: {exc}") from exc
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            raise ConfigError(f"{source}: must be a mapping")
        raw = loaded
        base = path.parent
        known = {"inventory", "rules", "docs", "drift"}
        unknown = sorted(set(raw) - known)
        if unknown:
            raise ConfigError(f"{source}: unknown key(s): {', '.join(unknown)}")
    else:
        source = "<defaults>"

    docs = raw.get("docs") or {}
    drift_raw = raw.get("drift") or {}
    if not isinstance(docs, dict) or not isinstance(drift_raw, dict):
        raise ConfigError(f"{source}: 'docs' and 'drift' must be mappings")
    unknown_docs = sorted(set(docs) - {"out", "title", "diagram_edge_types"})
    if unknown_docs:
        raise ConfigError(f"{source}: docs: unknown option(s): {', '.join(unknown_docs)}")
    drift = DriftSettings()
    for key, value in drift_raw.items():
        if not hasattr(drift, key):
            raise ConfigError(f"{source}: drift: unknown option '{key}'")
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ConfigError(f"{source}: drift.{key} must be a list of strings")
        setattr(drift, key, value)

    return Config(
        path=path,
        inventory=base / str(raw.get("inventory", "inventory")),
        rules=_merge_rules(raw.get("rules"), source),
        docs_out=base / str(docs.get("out", "site")),
        docs_title=str(docs.get("title", "Service catalog")),
        docs_diagram_edge_types=list(
            docs.get("diagram_edge_types", ["calls", "reads", "writes", "publishes", "consumes"])
        ),
        drift=drift,
    )

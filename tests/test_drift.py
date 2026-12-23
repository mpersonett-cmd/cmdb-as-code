from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cmdb_as_code.config import DriftSettings
from cmdb_as_code.drift import (
    Category,
    DriftInputError,
    detect_drift,
    image_repository,
    parse_kubernetes,
    parse_terraform,
)
from cmdb_as_code.loader import load_inventory
from cmdb_as_code.model import Inventory

from .conftest import EXAMPLES, FIXTURES, WriteInventory, record

K8S = EXAMPLES / "drift" / "kubectl-get-all.json"
TFSTATE = EXAMPLES / "drift" / "terraform.tfstate.json"


def summarise(findings: list[Any]) -> set[tuple[str, str, str | None]]:
    return {(f.category.value, f.object, f.attribute) for f in findings}


def test_example_fixtures_report_the_planted_drift(example_inventory: Inventory) -> None:
    settings = DriftSettings(ignore_namespaces=["kube-system", "monitoring"])
    report = detect_drift(
        example_inventory, settings, kubernetes=K8S, terraform=TFSTATE, cluster="k8s-main"
    )
    assert summarise(report.findings) == {
        ("missing", "Deployment fulfillment/warehouse-worker", None),
        ("mismatch", "Deployment storefront/web-frontend", "replicas"),
        ("mismatch", "Deployment storefront/checkout-api", "image"),
        ("mismatch", "Deployment payments/fraud-scorer", "namespace"),
        ("unmanaged", "Deployment storefront/promo-banner-experiment", None),
        ("unmanaged", "StatefulSet fulfillment/legacy-label-printer", None),
        ("missing", "module.storefront.aws_s3_bucket.product_images", None),
        ("mismatch", "module.fulfillment.aws_db_instance.orders", "instance_class"),
        ("mismatch", "module.platform.aws_eks_cluster.main", "version"),
        ("unmanaged", "module.fulfillment.aws_sqs_queue.order_events_dlq", None),
        ("unmanaged", "aws_s3_bucket.tmp_export", None),
    }
    assert report.counts() == {"missing": 2, "unmanaged": 4, "mismatch": 5}
    assert report.checked == {
        "kubernetes": {"declared": 10, "live": 11},
        "terraform": {"declared": 9, "live": 10},
    }
    web = next(f for f in report.findings if f.attribute == "replicas")
    assert (web.component, web.declared, web.live) == ("storefront/web-frontend", "3", "5")
    assert report.has_drift()
    assert not report.has_drift(set())


def test_findings_are_sorted(example_inventory: Inventory) -> None:
    report = detect_drift(example_inventory, DriftSettings(), kubernetes=K8S, terraform=TFSTATE)
    assert report.findings == sorted(report.findings, key=lambda f: f.sort_key())
    assert report.findings[0].source == "kubernetes"


def test_ignored_namespaces_are_configurable(example_inventory: Inventory) -> None:
    report = detect_drift(
        example_inventory, DriftSettings(ignore_namespaces=["kube-system"]), kubernetes=K8S
    )
    assert "StatefulSet monitoring/prometheus-agent" in {f.object for f in report.findings}


def test_cluster_filter_skips_components_on_other_clusters(example_inventory: Inventory) -> None:
    report = detect_drift(example_inventory, DriftSettings(), kubernetes=K8S, cluster="other")
    assert report.checked["kubernetes"]["declared"] == 0


def test_json_report_round_trips(example_inventory: Inventory) -> None:
    report = detect_drift(example_inventory, DriftSettings(), terraform=TFSTATE)
    data = json.loads(json.dumps(report.to_dict()))
    assert data["summary"] == {"missing": 1, "unmanaged": 2, "mismatch": 2}
    assert data["inputs"]["terraform"].endswith("terraform.tfstate.json")
    assert data["findings"][0]["message"].endswith("is declared but not found")


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("nginx", "docker.io/library/nginx"),
        ("nginx:1.27", "docker.io/library/nginx"),
        ("acme/app:2", "docker.io/acme/app"),
        ("ghcr.io/acme/app@sha256:abc", "ghcr.io/acme/app"),
        ("registry.example.com:5000/team/app:1.0", "registry.example.com:5000/team/app"),
        ("localhost/app", "localhost/app"),
        ("registry.example.com/team/app", "registry.example.com/team/app"),
    ],
)
def test_image_repository(ref: str, expected: str) -> None:
    assert image_repository(ref) == expected


def test_parse_kubernetes_skips_owned_and_other_kinds() -> None:
    data = json.loads(K8S.read_text())
    workloads = parse_kubernetes(data, ["Deployment", "StatefulSet", "DaemonSet", "CronJob"])
    kinds = {w.kind for w in workloads}
    assert kinds == {"Deployment", "StatefulSet", "CronJob"}
    cron = next(w for w in workloads if w.kind == "CronJob")
    assert cron.replicas is None
    assert cron.containers[0][1].endswith("catalog-importer:0.9.1")


def test_parse_kubernetes_single_object_and_default_replicas() -> None:
    obj = {
        "kind": "Deployment",
        "metadata": {"name": "a"},
        "spec": {"template": {"spec": {"containers": [{"name": "a", "image": "a"}]}}},
    }
    [w] = parse_kubernetes(obj, ["Deployment"])
    assert (w.namespace, w.replicas) == ("default", 1)


def test_parse_kubernetes_rejects_other_documents() -> None:
    with pytest.raises(DriftInputError, match="Kubernetes List"):
        parse_kubernetes([1, 2], ["Deployment"])


def test_container_selection(write_inventory: WriteInventory, tmp_path: Path) -> None:
    def k8s(**extra: Any) -> dict[str, Any]:
        return {"kubernetes": {"namespace": "ns", "kind": "Deployment", **extra}}

    root = write_inventory(
        record("app", runtime=k8s(container="app", image="reg.example.com/app")),
        record("other", runtime=k8s(container="nope", image="reg.example.com/other")),
    )
    inventory = load_inventory(root).inventory
    live = {
        "kind": "List",
        "items": [
            {
                "kind": "Deployment",
                "metadata": {"name": name, "namespace": "ns"},
                "spec": {
                    "replicas": 1,
                    "template": {
                        "spec": {
                            "containers": [
                                {"name": "sidecar", "image": "docker.io/envoy:1"},
                                {"name": name, "image": f"reg.example.com/{name}:1"},
                            ]
                        }
                    },
                },
            }
            for name in ("app", "other")
        ],
    }
    path = tmp_path / "live.json"
    path.write_text(json.dumps(live))
    report = detect_drift(inventory, DriftSettings(), kubernetes=path)
    assert summarise(report.findings) == {("mismatch", "Deployment ns/other", "container")}


def test_parse_terraform_show_json() -> None:
    resources = parse_terraform(
        json.loads((FIXTURES / "drift" / "terraform-show.json").read_text())
    )
    assert [r.address for r in resources] == [
        "aws_s3_bucket.stray",
        "module.data.aws_db_instance.main[0]",
    ]


def test_parse_terraform_raw_state_index_keys() -> None:
    state = {
        "version": 4,
        "resources": [
            {
                "module": "module.m",
                "mode": "managed",
                "type": "aws_sqs_queue",
                "name": "q",
                "instances": [{"index_key": "a", "attributes": {}}, {"attributes": {}}],
            }
        ],
    }
    assert [r.address for r in parse_terraform(state)] == [
        "module.m.aws_sqs_queue.q",
        'module.m.aws_sqs_queue.q["a"]',
    ]


def test_terraform_attribute_comparison(write_inventory: WriteInventory) -> None:
    root = write_inventory(
        record(
            "db",
            kind="database",
            runtime={
                "terraform": {
                    "address": "module.data.aws_db_instance.main[0]",
                    "attributes": {
                        "engine_version": "16.3",
                        "multi_az": True,
                        "allocated_storage": 100,
                        "tags.team": "data",
                        "iops": 3000,
                    },
                }
            },
        )
    )
    inventory = load_inventory(root).inventory
    report = detect_drift(
        inventory, DriftSettings(), terraform=FIXTURES / "drift" / "terraform-show.json"
    )
    mismatches = {(f.attribute, f.declared, f.live) for f in report.findings if f.attribute}
    assert mismatches == {("iops", "3000", "(absent)"), ("multi_az", "true", "false")}
    assert [f.object for f in report.findings if f.category is Category.UNMANAGED] == [
        "aws_s3_bucket.stray"
    ]


def test_bad_inputs(example_inventory: Inventory, tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(DriftInputError, match="invalid JSON"):
        detect_drift(example_inventory, DriftSettings(), kubernetes=bad)
    with pytest.raises(DriftInputError, match="cannot read"):
        detect_drift(example_inventory, DriftSettings(), terraform=tmp_path / "missing.json")
    bad.write_text('{"hello": "world"}')
    with pytest.raises(DriftInputError, match="Terraform state"):
        detect_drift(example_inventory, DriftSettings(), terraform=bad)

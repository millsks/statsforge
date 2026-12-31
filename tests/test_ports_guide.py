"""The ports guide has to match the settings, the code and the Kubernetes manifests."""

import re
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from statsforge_hub import settings as defaults  # noqa: E402

ROOT = Path(__file__).parents[1]
GUIDE = (ROOT / "docs" / "guides" / "processes-and-ports.md").read_text(encoding="utf-8")
PORTS = {name: int(port) for port, name in re.findall(r"^\| (\d+) \| ([^|]+?) \|", GUIDE, re.MULTILINE)}


def manifests(name):
    return list(yaml.safe_load_all((ROOT / "deploy" / "k8s" / name).read_text(encoding="utf-8")))


def test_the_defaults_in_the_code():
    assert (PORTS["Web"], PORTS["Proxy control"]) == (defaults.WEB_PORT, defaults.PROXY_API_PORT)
    assert (PORTS["Hub"], PORTS["Data gateway"]) == (defaults.HUB_PORT, defaults.GATEWAY_PORT)
    assert PORTS["Package gateway"] == defaults.PACKAGES_PORT
    assert PORTS["Session"] == defaults.SESSION_PORT


@pytest.mark.skipif(sys.platform == "win32", reason="local commands don't run on Windows")
def test_the_local_settings():
    from statsforge.dev import Project

    assert set(Project(ROOT).ports.values()) == set(PORTS.values()) - {PORTS["Session"]}


def test_the_application_pod_and_service():
    deployment, _, service, _ = manifests("app.yaml")
    containers = {container["name"]: container for container in deployment["spec"]["template"]["spec"]["containers"]}
    listening = {port["name"]: port["containerPort"] for item in containers.values() for port in item["ports"]}
    assert listening == {
        "web": PORTS["Web"],
        "hub": PORTS["Hub"],
        "data": PORTS["Data gateway"],
        "packages": PORTS["Package gateway"],
    }
    assert f"--port={PORTS['Web']}" in containers["proxy"]["command"]
    assert f"--api-port={PORTS['Proxy control']}" in containers["proxy"]["command"]
    assert "--api-ip=127.0.0.1" in containers["proxy"]["command"]
    assert {port["name"]: port["port"] for port in service["spec"]["ports"]} == {
        "web": 80,
        "hub": PORTS["Hub"],
        "data": PORTS["Data gateway"],
        "packages": PORTS["Package gateway"],
    }


def test_the_network_policies():
    specs = {policy["metadata"]["name"]: policy["spec"] for policy in manifests("network-policies.yaml")}
    policies = {name: spec["ingress"] for name, spec in specs.items()}
    allowed = {name: [[port["port"] for port in rule["ports"]] for rule in rules] for name, rules in policies.items()}
    assert allowed == {
        "sessions": [[PORTS["Session"]]],
        "app": [[PORTS["Web"]], [PORTS["Hub"], PORTS["Data gateway"], PORTS["Package gateway"]]],
    }
    assert "from" not in policies["app"][0]  # the web port is the only one open to everyone
    assert all("from" in rule for rule in (policies["app"][1], policies["sessions"][0]))

    # Sessions connect only to the application and DNS. An empty rule or one without "to" would allow everything.
    assert specs["sessions"]["policyTypes"] == ["Ingress", "Egress"]
    application, dns = specs["sessions"]["egress"]
    assert application["to"] == [{"podSelector": {"matchLabels": {"statsforge.dev/component": "app"}}}]
    assert [port["port"] for port in application["ports"]] == allowed["app"][1]
    assert set(dns["to"][0]) == {"namespaceSelector"}
    assert {port["port"] for port in dns["ports"]} == {53, 5353}


def test_the_optional_limits_name_what_the_application_uses():
    (policy,) = manifests("optional/app-egress.yaml")
    rules = policy["spec"]["egress"]
    assert all(rule["to"] and rule["ports"] for rule in rules)
    ports = {port["port"] for rule in rules for port in rule["ports"]}
    assert ports == {53, 5353, PORTS["Session"], 6443, 5432, 587, 443}

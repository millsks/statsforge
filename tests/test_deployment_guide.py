"""The deployment guide has to say what the manifests do, because people build their own from it."""

import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).parents[1]
GUIDE = (ROOT / "docs" / "guides" / "deployment.md").read_text(encoding="utf-8")


def manifests(name):
    """The first of each kind."""
    items = list(yaml.safe_load_all((ROOT / "deploy/k8s" / name).read_text(encoding="utf-8")))
    return {item["kind"]: item for item in reversed(items)}


def table(heading):
    """The rows of the first table under a heading, without backquotes."""
    lines = GUIDE.split(f"# {heading}\n", 1)[1].splitlines()
    start = next(number for number, line in enumerate(lines) if line.startswith("|"))
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip().replace("`", "") for cell in line.strip("|").split("|")])
    return rows


def words(text):
    return set(re.split(r",\s*", text))


APP = manifests("app.yaml")
DEPLOYMENT, POD = APP["Deployment"]["spec"], APP["Deployment"]["spec"]["template"]["spec"]
CONTAINERS = {container["name"]: container for container in POD["containers"]}


def test_one_replica():
    assert (DEPLOYMENT["replicas"], DEPLOYMENT["strategy"]["type"]) == (1, "Recreate")
    assert len({container["image"] for container in CONTAINERS.values()}) == 1


def test_containers():
    rows = {name: rest for name, *rest in table("Containers")}
    assert set(rows) == set(CONTAINERS)
    for name, (command, port, check) in rows.items():
        container = CONTAINERS[name]
        assert container["ports"][0]["containerPort"] == int(port)
        if name == "proxy":
            assert " ".join(container["command"]) in GUIDE and "tcpSocket" in container["readinessProbe"]
            continue
        assert " ".join(container["command"]) == command
        kind = {"Ready": "readinessProbe", "Live": "livenessProbe"}[check.split()[0]]
        if name == "hub":
            assert "tcpSocket" in container[kind] and "accepts connections" in check
        else:
            probe = container[kind]["httpGet"]
            assert probe["path"] in check.split() and probe["scheme"] == "HTTPS"
        assert len({"readinessProbe", "livenessProbe"} & set(container)) == 1


def test_environment():
    listed = {
        (variable, name): value for variable, names, value in table("Environment variables") for name in words(names)
    }
    actual = {
        (item["name"], name): item.get("value") for name, box in CONTAINERS.items() for item in box.get("env", [])
    }
    assert set(listed) == set(actual)
    assert all(value is None or value in listed[key] for key, value in actual.items())


def test_volumes():
    listed = {(path, name) for path, names, _ in table("Volumes") for name in words(names)}
    actual = {(mount["mountPath"], name) for name, box in CONTAINERS.items() for mount in box["volumeMounts"]}
    assert listed == actual
    assert POD["automountServiceAccountToken"] is False


def test_certificates():
    """Each container gets its own folder, and only the one that runs first can sign for the application."""
    (first,) = POD["initContainers"]
    assert " ".join(first["command"]) in GUIDE
    assert {item["name"] for item in first["env"]} == {"STATSFORGE_SETTINGS", "STATSFORGE_NAMESPACE"}
    for name, container in CONTAINERS.items():
        mounts = {mount["name"]: mount for mount in container["volumeMounts"]}
        assert mounts["certificates"]["subPath"] == name and mounts["certificates"]["readOnly"] is True
        assert "authorities" not in mounts
    volumes = {volume["name"]: volume for volume in POD["volumes"]}
    assert volumes["authorities"]["secret"]["secretName"] == "statsforge-certificates"
    assert volumes["web-certificate"]["secret"] == {"secretName": "statsforge-web", "optional": True}
    assert volumes["certificates"]["emptyDir"] == {"medium": "Memory"}


def test_sessions_get_names():
    items = yaml.safe_load_all((ROOT / "deploy/k8s/app.yaml").read_text(encoding="utf-8"))
    (sessions,) = [item for item in items if item["metadata"]["name"] == "statsforge-sessions"]
    assert sessions["spec"]["clusterIP"] == "None"
    assert sessions["spec"]["selector"] == {"statsforge.dev/component": "session"}


def test_security():
    for container in (*POD["initContainers"], *CONTAINERS.values()):
        assert container["securityContext"] == {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        }


def test_service():
    ports = {(str(port["port"]), port["name"]) for port in APP["Service"]["spec"]["ports"]}
    assert {(port, name) for port, name, _ in table("Service and addresses")} == ports
    assert APP["Service"]["metadata"]["name"] == "statsforge"


def test_permissions():
    listed = {(frozenset(words(resources)), frozenset(words(verbs))) for resources, verbs in table("Permissions")}
    rules = manifests("rbac.yaml")["Role"]["rules"]
    assert listed == {(frozenset(rule["resources"]), frozenset(rule["verbs"])) for rule in rules}


def test_sizes():
    rows = {name: rest for name, *rest in table("Size the namespace")}
    for name, container in CONTAINERS.items():
        requests, limits = container["resources"]["requests"], container["resources"]["limits"]
        assert rows[name] == [requests["cpu"], requests["memory"], limits["memory"]]
        # Kubernetes reserves the whole limit when there is no request, and then the pod may not fit anywhere.
        assert set(limits) <= set(requests), name
    disk = CONTAINERS["gateway"]["resources"]
    for kind in ("requests", "limits"):
        assert disk[kind]["ephemeral-storage"] in GUIDE


def test_the_hub_gets_no_more_than_it_uses():
    """Starting a session reads the hub's own pod, and creates a pod and a home claim."""
    allowed = {resource for rule in manifests("rbac.yaml")["Role"]["rules"] for resource in rule["resources"]}
    assert allowed == {"pods", "persistentvolumeclaims", "events"}
    assert manifests("rbac.yaml")["Role"]["kind"] == "Role"  # never a ClusterRole


def test_the_jobs_match_the_application():
    """Each part of the check has that container's own secrets and command, and the same security settings."""
    volumes = {volume["name"]: volume for volume in POD["volumes"]}
    check = manifests("jobs/check.yaml")["Job"]["spec"]["template"]["spec"]
    assert [container["name"] for container in check["containers"]] == ["hub", "gateway", "packages"]
    assert [one for one in check["volumes"] if "secret" in str(one)] == [
        volumes[name]
        for name in (
            "authorities",
            "hub-secrets",
            "job-secrets",
            "alert-secrets",
            "gateway-secrets",
            "packages-secrets",
            "source-secrets",
        )
    ]
    restore = manifests("jobs/restore-database.yaml")["Job"]["spec"]["template"]["spec"]
    guide = (ROOT / "docs" / "guides" / "upgrade.md").read_text(encoding="utf-8")
    for pod in (check, restore):
        assert pod["automountServiceAccountToken"] is False
        for container in pod["containers"]:
            assert container["securityContext"] == CONTAINERS["hub"]["securityContext"]
            assert container["image"] == CONTAINERS["hub"]["image"]
            assert " ".join(container["command"]).removesuffix(" restore") in guide
    for container in check["containers"]:
        secrets = {mount["name"] for mount in container["volumeMounts"] if "secrets" in mount["name"]}
        wanted = {
            mount["name"] for mount in CONTAINERS[container["name"]]["volumeMounts"] if "secrets" in mount["name"]
        }
        assert secrets == wanted

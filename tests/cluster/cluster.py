"""Install Statsforge into a throwaway Kubernetes cluster, the way a company would install it.

    pixi run cluster-nodes    make a cluster with three nodes first, if you want one (needs k3d)
    pixi run cluster-up       build the packages and one image, then install them with made-up users
    pixi run cluster-check    sign in, start sessions, and try to cross from one team to another
    pixi run cluster-open     use it in a browser
    pixi run cluster-down     remove it

It needs Docker and a cluster that runs Docker's images, such as Colima's. docs/guides/test-cluster.md has the steps.
"""

import contextlib
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parents[2]
HERE = Path(__file__).parent
NAMESPACE, IMAGE = "statsforge-test", "statsforge:dev"
BUILD = ROOT / ".dev" / "cluster"
# The same address on this computer and inside the image, because pixi.lock records it.
CHANNEL = Path("/tmp/statsforge-test-channel")  # noqa: S108
BASE = "registry.access.redhat.com/ubi9/ubi-minimal:latest"
LOCAL = re.compile(r"colima(-.+)?|k3d-.+|default|k3s|rancher-desktop")
SECRETS = ROOT / ".dev" / "cluster-secrets"
AUTHORITY = SECRETS / "certificates" / "application-ca.crt"  # what signs the web page's certificate here
NODES, K3S = "statsforge", "rancher/k3s:v1.37.4-k3s1"


def say(message: str):
    print(f"[cluster] {message}", flush=True)


def run(*command, **options):
    done = subprocess.run([*map(str, command)], text=True, **options)
    if done.returncode:
        sys.exit(f"This failed: {' '.join(map(str, command))}\n{done.stderr or ''}")
    return done.stdout


def context() -> str:
    """The cluster in use. Anything that doesn't look like a local one is refused, so a work cluster is safe."""
    found = (
        os.environ.get("STATSFORGE_CLUSTER_CONTEXT")
        or run("kubectl", "config", "current-context", capture_output=True).strip()
    )
    if not LOCAL.fullmatch(found) and found != os.environ.get("STATSFORGE_CLUSTER_CONTEXT"):
        sys.exit(f"{found!r} doesn't look like a cluster on this computer. Switch with `kubectl config use-context`.")
    return found


def kubectl(*arguments, **options):
    command = ("kubectl", "--context", context(), "-n", NAMESPACE, *arguments)
    return run(*command, **({"capture_output": True} | options))


def docker(*arguments, **options):
    name = context()
    chosen = ("--context", name) if name.startswith("colima") else ()
    return run("docker", *chosen, *arguments, **options)


def apply(kind: str, *arguments):
    """Create something from files or values, or replace it."""
    made = kubectl("create", *kind.split(), *arguments, "--dry-run=client", "-o", "yaml")
    kubectl("apply", "-f", "-", input=made)


def build():
    say("Building the packages")
    run(sys.executable, "release/conda.py", cwd=ROOT, stdout=subprocess.DEVNULL, env=_with_release_tools())
    shutil.rmtree(CHANNEL, ignore_errors=True)
    for folder in (file.parent for file in (ROOT / "dist" / "conda").glob("*/repodata.json")):
        CHANNEL.joinpath(folder.name).mkdir(parents=True)
        for file in (*folder.glob("*.conda"), folder / "repodata.json"):
            shutil.copy(file, CHANNEL / folder.name)

    say("Making a platform folder")
    shutil.rmtree(BUILD, ignore_errors=True)
    BUILD.parent.mkdir(exist_ok=True)
    channels = ("--channel", CHANNEL.as_uri(), "--channel", "https://conda.anaconda.org/conda-forge")
    run("statsforge", "init", BUILD, *channels, stdout=subprocess.DEVNULL)
    run("pixi", "lock", cwd=BUILD, env=_clean())

    say("Building the image. The first time takes a few minutes.")
    # Only this test needs the channel inside the image. Everyone else's channels are on the network.
    recipe = f"FROM {BASE}\nCOPY . {CHANNEL}\n"
    (CHANNEL / "Containerfile").write_text(recipe)
    docker("build", "-q", "-f", CHANNEL / "Containerfile", "-t", "statsforge-test-base", CHANNEL)
    docker("build", "-f", BUILD / "Containerfile", "--build-arg", "BASE=statsforge-test-base", "-t", IMAGE, BUILD)


def nodes():
    """Three nodes as containers. They share one folder, which stands in for network storage."""
    if not shutil.which("k3d"):
        sys.exit("This needs k3d. See https://k3d.io, or run `brew install k3d`.")
    shared = f"{NODES}-storage:/var/lib/rancher/k3s/storage@all"
    options = ("--servers", "1", "--agents", "2", "--volume", shared, "--image", K3S, "--no-lb", "--wait")
    run("k3d", "cluster", "create", NODES, *options, "--k3s-arg", "--disable=traefik@server:0")
    say(f"Made a cluster with three nodes, and switched kubectl to it. Remove it with `k3d cluster delete {NODES}`.")


def copy_image():
    """Nodes that run in containers can't see Docker's images, so they need copies."""
    if context().startswith("k3d-"):
        say("Copying the image to each node")
        run("k3d", "image", "import", IMAGE, "-c", context().removeprefix("k3d-"), stdout=subprocess.DEVNULL)


def _clean() -> dict:
    return {name: value for name, value in os.environ.items() if not name.startswith(("PIXI_", "CONDA_"))}


def _with_release_tools() -> dict:
    tools = ROOT / ".pixi" / "envs" / "release" / "bin"
    run("pixi", "install", "--manifest-path", ROOT / "pixi.toml", "-e", "release", env=_clean())
    return {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}


def share_storage():
    """k3s's own storage refuses folders that several pods use, unless it is told that every node shares one path."""
    name, namespace = "local-path-config", ("-n", "kube-system")
    config = json.loads(kubectl("get", "configmap", name, *namespace, "-o", "jsonpath={.data.config\\.json}"))
    if "sharedFileSystemPath" in config:
        return
    path = config["nodePathMap"][0]["paths"][0]
    patch = {"data": {"config.json": json.dumps({"nodePathMap": [], "sharedFileSystemPath": path})}}
    kubectl("patch", "configmap", name, *namespace, "--type", "merge", "-p", json.dumps(patch))
    kubectl("rollout", "restart", "deployment/local-path-provisioner", *namespace)
    kubectl("rollout", "status", "deployment/local-path-provisioner", *namespace, "--timeout=120s")


def make_secrets():
    folder = SECRETS
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)

    def value(name: str) -> str:
        file = folder / name
        if not file.exists():
            file.write_text(secrets.token_hex(32))
        return f"{file}"

    client = folder / "oidc-client-secret"
    client.write_text("dev-only-not-a-secret")  # the made-up sign-in's own
    git = folder / "git-client-secret"
    git.write_text("dev-only-not-a-secret-for-git")
    jobs = folder / "jobs-client-secret"
    jobs.write_text("dev-only-not-a-secret-for-jobs")
    teams = ("retail-banking--fraud-analytics", "commercial-banking--credit-risk")
    passwords = {name: value(f"database-{name}") for name in ("admin", "hub", "read", "write")}
    contents = {
        "postgres": passwords,
        "statsforge-hub": {
            "hub-database-password": passwords["hub"],
            "oidc-client-secret": client,
            "git-github-secret": git,
            "crypt-keys": value("crypt-keys"),
            "cookie-secret": value("cookie-secret"),
        },
        "statsforge-jobs": dict.fromkeys(teams, jobs),
        "statsforge-data": {
            "database-read-password": passwords["read"],
            "database-write-password": passwords["write"],
        },
        "statsforge-internal": {name: value(name) for name in ("proxy-token", "gateway-token")},
    }
    contents |= make_certificates(folder)
    for name, files in contents.items():
        apply(f"secret generic {name}", *(f"--from-file={key}={file}" for key, file in files.items()))


def make_certificates(folder: Path) -> dict:
    """What an administrator makes once. The database's stands in for one from the company's own authority."""
    from statsforge_hub import certificates

    ours, database = folder / "certificates", folder / "database-tls"
    if not ours.exists():
        certificates.make(ours)
        certificates.make(database)
        for name, content in zip(
            ("tls.crt", "tls.key"),
            certificates.Authority(database, certificates.APPLICATION).issue("postgres", ["postgres"]),
            strict=True,
        ):
            (database / name).write_bytes(content)
    shutil.copy(database / "application-ca.crt", HERE / "overlay" / "database-ca.crt")
    return {
        "statsforge-certificates": {file.name: file for file in ours.iterdir()},
        "postgres-tls": {name: database / name for name in ("tls.crt", "tls.key")},
    }


def install():
    say(f"Installing into the namespace {NAMESPACE}")
    copy_image()
    share_storage()
    run("kubectl", "--context", context(), "apply", "-f", HERE / "overlay" / "namespace.yaml", capture_output=True)
    make_secrets()
    examples = ROOT / "examples"
    apply("configmap idp", f"--from-file=start.py={HERE / 'idp.py'}", *(f"--from-file={file}" for file in _pretend()))
    apply("configmap postgres-tables", *(f"--from-file={file}" for file in examples.glob("database/*.sql")))
    apply("configmap sas-examples", f"--from-file={examples / 'libraries' / 'fraud' / 'alerts.xpt'}")
    kubectl("delete", "job", "fill-sas-drive", "--ignore-not-found")
    kubectl("apply", "-k", HERE / "overlay")
    kubectl("rollout", "restart", "deployment/statsforge")  # the image's name is the same after a rebuild
    say("Waiting for it to start")
    wait("rollout", "status", "deployment/postgres")
    wait("wait", "--for=condition=complete", "job/fill-sas-drive")
    wait("rollout", "status", "deployment/statsforge")


def wait(*arguments):
    """Wait for something to be ready. If it isn't in time, show what the cluster knows about it."""
    command = ["kubectl", "--context", context(), "-n", NAMESPACE]
    if not subprocess.run([*command, *arguments, "--timeout=300s"], stdout=subprocess.DEVNULL).returncode:
        return
    say("It didn't start in time. This is what the cluster says:")
    subprocess.run([*command, "get", "pods"])
    warnings = ("get", "events", "--field-selector=type=Warning", "--sort-by=.lastTimestamp")
    subprocess.run([*command, *warnings, "-o", "custom-columns=ABOUT:.involvedObject.name,MESSAGE:.message"])
    for name in ("hub", "proxy", "gateway", "packages", "idp"):
        print(f"--- {name}", flush=True)
        subprocess.run([*command, "logs", "deployment/statsforge", "-c", name, "--tail=15"])
    sys.exit("After fixing the cause, `pixi run cluster-install` tries again without building the image.")


def _pretend() -> list[Path]:
    """The made-up sign-in and Git server."""
    return [ROOT / "packages" / "cli" / "src" / "statsforge" / name for name in ("devidp.py", "devgit.py")]


def up():
    context()
    build()
    install()
    say("Ready. Use it with `pixi run cluster-open`, or check it with `pixi run cluster-check`.")


@contextlib.contextmanager
def forwarded():
    """Make it reachable at https://127.0.0.1:8000, the made-up sign-in at 8090 and Git server at 8091."""
    command = ["kubectl", "--context", context(), "-n", NAMESPACE, "port-forward"]
    options = {"stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE, "text": True}
    tunnels = [
        subprocess.Popen([*command, "service/statsforge", "8000:80"], **options),
        subprocess.Popen([*command, "deployment/statsforge", "8090:8090", "8091:8091"], **options),
    ]
    try:
        answered = _answers("https://127.0.0.1:8000/hub/health")
        if answered:
            yield "https://127.0.0.1:8000"
    finally:
        for tunnel in tunnels:
            tunnel.terminate()
        said = "".join(tunnel.communicate()[1] for tunnel in tunnels)
    if not answered:
        raise RuntimeError(f"Statsforge didn't answer on port 8000. Port forwarding said:\n{said or 'nothing'}")


def _answers(url: str) -> bool:
    tls = ssl.create_default_context(cafile=str(AUTHORITY))
    for _ in range(60):
        try:
            with urllib.request.urlopen(url, timeout=2, context=tls):  # noqa: S310
                return True
        except urllib.error.URLError, OSError:
            time.sleep(1)
    return False


def open_it():
    with forwarded() as url:
        say(f"Ready at {url}. Press Ctrl+C to stop.")
        say("Your browser will warn you, because it doesn't know this test's certificate authority. Continue anyway.")
        with contextlib.suppress(KeyboardInterrupt):
            while True:
                time.sleep(1)


def down():
    run("kubectl", "--context", context(), "delete", "namespace", NAMESPACE, "--ignore-not-found")
    run("kubectl", "--context", context(), "delete", "storageclass", "shared-files", "--ignore-not-found")
    shutil.rmtree(ROOT / ".dev" / "cluster-secrets", ignore_errors=True)  # they only fit the database just deleted


if __name__ == "__main__":
    {"nodes": nodes, "up": up, "install": install, "open": open_it, "down": down}[sys.argv[1]]()

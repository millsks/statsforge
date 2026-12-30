#!/bin/sh
# Check an image the way OpenShift runs it: an unknown user ID in group 0, with a read-only filesystem.
#   deploy/images/smoke.sh <image>          one image with the application and the data science pack
#   deploy/images/smoke.sh <image> pack     a pack's own image
#
# Set CHANNEL to a channel that holds statsforge-sas, if conda-forge doesn't have this version.
set -eu
image=$1 kind=${2:-app}
channels=${CHANNEL:+\"$CHANNEL\", }\"https://conda.anaconda.org/conda-forge\"
run="${CONTAINER_TOOL:-docker} run --rm --user 123456:0 --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges"

# Built from packages, with their licenses and nothing from the machine that built it.
$run "$image" sh -c '[ "$(ls /app/licenses | wc -l)" -gt 100 ] && [ ! -e /app/packages ] && [ ! -e /app/.dev ]'
$run "$image" sh -c 'grep -q "Red Hat Enterprise Linux 9" /etc/redhat-release /etc/os-release'
case $kind in
app)
    secrets=$(mktemp -d) && trap 'rm -rf "$secrets"' EXIT
    for name in gateway-token database-read-password database-write-password; do echo x > "$secrets/$name"; done
    chmod 755 "$secrets" && chmod 644 "$secrets"/*
    $run "$image" python -c 'import kubespawner, oauthenticator, psycopg2, statsforge_hub.hooks, statsforge_spawners.kubernetes'
    $run "$image" python -m statsforge_hub --version
    $run "$image" configurable-http-proxy --version
    # Each gateway starts with a certificate, made the way a deployment does it.
    settings="-v $PWD/deploy/k8s/statsforge.toml:/etc/statsforge/statsforge.toml:ro -e STATSFORGE_SETTINGS=/etc/statsforge/statsforge.toml"
    for part in "gateway server 8082" "packages packages 8083"; do
        set -- $part
        $run $settings -v "$secrets:/etc/statsforge-secrets:ro" -e STATSFORGE_HUB_API_URL=https://hub/hub/api \
            -e STATSFORGE_CERTIFICATES="/tmp/parts/$1" -e MODULE="$2" -e PORT="$3" "$image" sh -c '
            python -m statsforge_hub.certificates make /tmp/authorities &&
            python -m statsforge_hub.certificates issue /tmp/authorities /tmp/parts &&
            { python -m "statsforge_gateway.$MODULE" & sleep 8; } && python -c "
import os, ssl, urllib.request
trusted = ssl.create_default_context(cafile=os.environ[\"STATSFORGE_CERTIFICATES\"] + \"/application-ca.crt\")
print(urllib.request.urlopen(\"https://127.0.0.1:\" + os.environ[\"PORT\"] + \"/health\", context=trusted).read())"'
    done
    # Sessions use the pack's environment in this image, the way the hub starts them.
    run="$run -e PATH=/app/.pixi/envs/data-science/bin:/usr/bin:/bin"
    ;;
esac

$run "$image" jupyterhub-singleuser --version
$run "$image" python -c 'import jupyterlab, pyreadstat, statsforge_sas; print("libraries load")'
# Spark is a Java program, which this image has to hold. This runs as the image's own user, as Kubernetes does.
if $run "$image" python -c 'import pyspark' 2> /dev/null; then
    ${run%%--user*}${run#*--user 123456:0 } "$image" python -c '
from pyspark.sql import SparkSession
spark = SparkSession.builder.master("local[1]").getOrCreate()
assert spark.range(5).selectExpr("sum(id)").first()[0] == 10
print("Spark runs")'
fi
# A personal project installs and runs, although the image is read-only.
$run --network host --tmpfs /work:exec,mode=1777 -e HOME=/work/home -e PIXI_CACHE_DIR=/work/cache \
    -e STATSFORGE_PROJECTS="{\"channels\": [$channels], \"pypi_index\": \"https://pypi.org/simple\"}" "$image" sh -c '
    mkdir -p "$HOME" && python -c "import statsforge_sas as s; s.new_project(\"trial\", pypi=[\"cowsay\"])" &&
    cd "$HOME/projects/trial" && pixi run --locked python -c "import cowsay, statsforge_sas; print(\"project runs\")"'
echo "$image is fine"

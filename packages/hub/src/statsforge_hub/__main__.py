"""Start the hub: ``python -m statsforge_hub``. Anything after that is passed to JupyterHub."""

import os
import sys
from pathlib import Path

if __name__ == "__main__":
    config = Path(__file__).with_name("jupyterhub_config.py")
    os.execv(sys.executable, [sys.executable, "-m", "jupyterhub", "-f", str(config), *sys.argv[1:]])  # noqa: S606

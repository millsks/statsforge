"""How a session gets its certificate. The same on Kubernetes and on one computer."""

import os
from pathlib import Path

from statsforge_hub import certificates


class HasCertificate:
    """Gives each session a new certificate, in its environment beside its token.

    JupyterHub would keep them in files, and on Kubernetes in a Secret for each session. The hub would then need the
    right to create and delete Secrets.
    """

    _certificate = ""

    def session_hosts(self) -> list[str]:
        """Where the proxy and the hub find this session."""
        return list(certificates.HERE)

    async def create_certs(self):
        folder = Path(os.environ[certificates.FOLDER])
        self._certificate = certificates.for_session(folder, f"session {self._log_name}", self.session_hosts())
        return {}

    async def move_certs(self, paths):
        return paths

    def get_env(self):
        environment = super().get_env()
        if self._certificate:
            environment["STATSFORGE_SESSION_CERTIFICATE"] = self._certificate
        return environment

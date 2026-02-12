import os

# Base Config
c.JupyterHub.db_url = os.environ.get(
    "HUB_DB_URL", "postgresql://jupyterhub:changeme@postgres/jupyterhub"
)

# Optional: serve JupyterHub behind a path prefix (recommended for server deploy).
# Example: set `JUPYTERHUB_BASE_URL=/jupyter` and put Nginx proxy at `/jupyter/`.
def _normalize_base_url(value: str) -> str:
    base = (value or "/").strip()
    if not base.startswith("/"):
        base = f"/{base}"
    if not base.endswith("/"):
        base = f"{base}/"
    return base

base_url = _normalize_base_url(os.environ.get("JUPYTERHUB_BASE_URL", "/"))
c.JupyterHub.bind_url = f"http://0.0.0.0:8000{base_url}"

# Auth - DummyAuthenticator (any username; optional shared password)
from jupyterhub.auth import DummyAuthenticator

c.JupyterHub.authenticator_class = DummyAuthenticator
dummy_password = os.environ.get("DUMMY_PASSWORD")
if dummy_password:
    c.DummyAuthenticator.password = dummy_password
c.Authenticator.admin_users = {"admin", "teacher1"}
c.JupyterHub.admin_access = True

# Multi-tenant: each user gets a dedicated notebook container.
from dockerspawner import DockerSpawner

network_name = os.environ.get("DOCKER_NETWORK_NAME", "training-network")
notebook_image = os.environ.get("DOCKER_NOTEBOOK_IMAGE", "training-lab:latest")

c.JupyterHub.spawner_class = DockerSpawner

# Hub listens inside its container; other containers reach it via service name.
c.JupyterHub.hub_ip = "0.0.0.0"
c.JupyterHub.hub_connect_ip = os.environ.get("HUB_CONNECT_IP", "jupyterhub")

c.DockerSpawner.image = notebook_image
c.DockerSpawner.network_name = network_name
c.DockerSpawner.use_internal_ip = True
c.DockerSpawner.extra_host_config = {"network_mode": network_name}

# Persist per-user work directory via a dedicated docker volume.
c.DockerSpawner.remove = True
c.DockerSpawner.volumes = {
    "training-user-{username}": {"bind": "/home/jovyan/work", "mode": "rw"},
    # Shared read-only materials.
    "training-course-materials": {"bind": "/home/jovyan/course", "mode": "ro"},
    "training-shared-datasets": {"bind": "/home/jovyan/datasets", "mode": "ro"},
}

# Root includes work + course + datasets. Land on work by default.
c.DockerSpawner.notebook_dir = "/home/jovyan"
c.Spawner.default_url = "/lab/tree/work"

# Allow embedding JupyterLab in the portal iframe (different port => relax CSP).
c.Spawner.args = [
    "--ServerApp.allow_origin=*",
    # JupyterLab kernel channels uses WebSockets, which performs strict origin checks.
    # When running behind reverse proxies, the Host header reaching the single-user server
    # may differ from the browser Origin. Allow all origins for teaching-platform embeds.
    "--ServerApp.allow_origin_pat=.*",
    "--ServerApp.disable_check_xsrf=True",
    '--ServerApp.tornado_settings={"headers":{"Content-Security-Policy":"frame-ancestors *","Access-Control-Allow-Origin":"*"}}',
]

# Default: Hub home
c.JupyterHub.default_url = "/hub/home"

# Service token for the training platform backend to manage user servers.
service_token = os.environ.get("EXPERIMENT_MANAGER_API_TOKEN", "").strip()
if service_token:
    c.JupyterHub.services = [
        {
            "name": "experiment-manager",
            "api_token": service_token,
            "admin": True,
        }
    ]

# Logs
c.JupyterHub.log_level = "INFO"
c.Spawner.debug = False
# Allow Prometheus to scrape /hub/metrics without Hub auth.
c.JupyterHub.authenticate_prometheus = False

# Allow embedding Hub pages as well (login page shown inside iframe on first access).
c.JupyterHub.tornado_settings = {
    "headers": {
        "Content-Security-Policy": "frame-ancestors 'self' http://localhost:8080 *",
        "Access-Control-Allow-Origin": "*",
    },
    # Respect X-Forwarded-* headers when running behind Nginx / TLS termination.
    "xheaders": True,
}

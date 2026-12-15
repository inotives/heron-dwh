"""The orchestrator's only path to Docker: ``docker-py`` through ``docker-proxy`` (D7).

The backend reaches the Docker API only at ``DOCKER_HOST``
(``tcp://docker-proxy:2375``); it never mounts the Docker socket. This module
wraps the few calls the orchestrator needs, so the orchestrator can be tested
with a fake. All calls are blocking; the orchestrator runs them in threads.

Nothing here returns or logs a container's ``Env`` or full inspect output:
callers get only the fields named in the small dataclasses below.
"""

import contextlib
import socket
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

import docker
from docker.errors import APIError, NotFound

COMPOSE_PROJECT_LABEL: Final = "com.docker.compose.project"
COMPOSE_NETWORK_LABEL: Final = "com.docker.compose.network"
MANAGED_LABEL: Final = "heron.managed"
JOB_RUN_LABEL: Final = "heron.job_run_id"
JOB_TYPE_LABEL: Final = "heron.job_type"
PROJECT_LABEL: Final = "heron.compose_project"
GATEWAY_MODE_OPTION: Final = "com.docker.network.bridge.gateway_mode_ipv4"
API_TIMEOUT_SECONDS: Final = 30
STREAM_HEADER_BYTES: Final = 8
STDOUT: Final = 1
STDERR: Final = 2


@dataclass(frozen=True)
class NetworkInfo:
    name: str
    internal: bool
    gateway_isolated: bool


@dataclass(frozen=True)
class ContainerInfo:
    id: str
    name: str
    status: str  # created | running | exited | ...
    exit_code: int | None
    job_run_id: str | None

    @property
    def running(self) -> bool:
        return self.status in {"running", "restarting", "paused"}


class DockerGateway:
    """Thin, blocking wrapper over docker-py. Create it from the environment."""

    def __init__(self, client: docker.DockerClient | None = None) -> None:
        self._client = client or docker.from_env(timeout=API_TIMEOUT_SECONDS)

    def close(self) -> None:
        self._client.close()

    def ping(self) -> bool:
        return bool(self._client.ping())

    def own_compose_project(self) -> str:
        """The Compose project of the backend's own container.

        A Compose container's hostname is its short id unless the service sets
        ``hostname``, which this project never does.
        """
        container = self._client.containers.get(socket.gethostname())
        project = (container.labels or {}).get(COMPOSE_PROJECT_LABEL, "")
        if not project:
            raise LookupError("backend container has no Compose project label")
        return project

    @staticmethod
    def _network_info(network) -> NetworkInfo:
        attrs = network.attrs or {}
        options = attrs.get("Options") or {}
        return NetworkInfo(
            name=network.name,
            internal=bool(attrs.get("Internal")),
            gateway_isolated=options.get(GATEWAY_MODE_OPTION) == "isolated",
        )

    def find_network(self, project: str, key: str) -> NetworkInfo | None:
        found = self._client.networks.list(
            filters={
                "label": [f"{COMPOSE_PROJECT_LABEL}={project}", f"{COMPOSE_NETWORK_LABEL}={key}"]
            }
        )
        if len(found) != 1:
            return None
        return self._network_info(self._client.networks.get(found[0].id))

    def create_network(self, project: str, key: str) -> NetworkInfo:
        """Create a plain bridge network with the project's Compose labels."""
        network = self._client.networks.create(
            f"{project}_{key}",
            driver="bridge",
            labels={COMPOSE_PROJECT_LABEL: project, COMPOSE_NETWORK_LABEL: key},
        )
        return self._network_info(self._client.networks.get(network.id))

    def create_container(self, kwargs: dict[str, Any]) -> str:
        image = kwargs["image"]
        rest = {key: value for key, value in kwargs.items() if key != "image"}
        return self._client.containers.create(image, **rest).id

    def connect_network(self, network_name: str, container_id: str) -> None:
        self._client.networks.get(network_name).connect(container_id)

    def start(self, container_id: str) -> None:
        self._client.api.start(container_id)

    def _info(self, container) -> ContainerInfo:
        state = (container.attrs or {}).get("State") or {}
        return ContainerInfo(
            id=container.id,
            name=container.name,
            status=state.get("Status", container.status),
            exit_code=state.get("ExitCode") if state.get("Status") == "exited" else None,
            job_run_id=(container.labels or {}).get(JOB_RUN_LABEL),
        )

    def inspect(self, container_id: str) -> ContainerInfo | None:
        try:
            return self._info(self._client.containers.get(container_id))
        except NotFound:
            return None

    def list_managed(self, project: str) -> list[ContainerInfo]:
        containers = self._client.containers.list(
            all=True,
            filters={"label": [f"{MANAGED_LABEL}=true", f"{PROJECT_LABEL}={project}"]},
        )
        return [self._info(container) for container in containers]

    def kill(self, container_id: str) -> bool:
        """Kill a running container; False when it is gone or already stopped."""
        try:
            self._client.api.kill(container_id)
        except NotFound:
            return False
        except APIError as exc:
            if exc.status_code == 409:  # not running
                return False
            raise
        return True

    def wait(self, container_id: str) -> int:
        """The exit code of a stopped container (returns at once once it stopped)."""
        return int(self._client.api.wait(container_id, timeout=API_TIMEOUT_SECONDS)["StatusCode"])

    def remove(self, container_id: str) -> None:
        with contextlib.suppress(NotFound):
            self._client.api.remove_container(container_id, force=True)

    def log_frames(self, container_id: str) -> Iterator[tuple[int, bytes]]:
        """Follow a container's logs as (stream, bytes) frames until it stops.

        Uses ``GET /containers/{id}/logs?follow=1`` (not ``attach``, which needs
        a hijacked connection through docker-proxy) and parses the multiplexed
        frames itself, because docker-py's helper drops the stream id.
        """
        api = self._client.api
        response = api._get(
            api._url("/containers/{0}/logs", container_id),
            params={"follow": 1, "stdout": 1, "stderr": 1, "timestamps": 0},
            stream=True,
        )
        api._raise_for_status(response)
        api._disable_socket_timeout(api._get_raw_response_socket(response))
        try:
            while True:
                header = response.raw.read(STREAM_HEADER_BYTES)
                if len(header) < STREAM_HEADER_BYTES:
                    return
                stream, length = struct.unpack(">BxxxL", header)
                if not length:
                    continue
                data = response.raw.read(length)
                if not data:
                    return
                yield stream, data
        finally:
            response.close()

"""D18 network isolation probes (IP-0001 decision 3; Phase 0 exit criteria).

Short-lived containers from heron-backend:latest join the same networks as
each worker type (see docker/compose.test.yml) and report, as JSON, whether
TCP connects and DNS lookups succeed. docker-proxy is probed by service name
and by its IP address on the docker network, so a DNS failure alone cannot
pass the check. control-probe, on the docker network, first proves that
docker-proxy is listening at both addresses.

The internet checks use a TCP connect to a public IP address and a DNS lookup
of a public name. The positive ingest case is skipped, with a reason, when
the host itself is offline.
"""

import json
import socket
import subprocess
import time

import pytest

from tests.integration.conftest import ComposeStack

pytestmark = pytest.mark.integration

PUBLIC_IP = "1.1.1.1"
PUBLIC_PORT = 443
PUBLIC_NAME = "example.com"
PROXY_PORT = 2375
DB_PORT = 5432
RESULT_PREFIX = "PROBE_RESULT "

# Runs inside the probe container with `python -c`. Prints one JSON line:
# {"<label>": "ok" | "<error type>"}.
PROBE_CODE = """
import json, socket, sys
results = {}
for label, kind, host, port in json.loads(sys.argv[1]):
    try:
        if kind == "dns":
            socket.getaddrinfo(host, None)
        else:
            socket.create_connection((host, port), timeout=3).close()
        results[label] = "ok"
    except OSError as exc:
        results[label] = type(exc).__name__ + ":" + str(exc.errno)
print("PROBE_RESULT " + json.dumps(results), flush=True)
"""


def run_probe(stack: ComposeStack, service: str, targets: list[tuple]) -> dict[str, str]:
    result = stack.compose(
        "--profile",
        "probes",
        "run",
        "--rm",
        "--no-deps",
        "--no-TTY",
        service,
        "python",
        "-c",
        PROBE_CODE,
        json.dumps(targets),
        timeout=180,
    )
    for line in result.stdout.splitlines():
        if line.startswith(RESULT_PREFIX):
            return json.loads(line.removeprefix(RESULT_PREFIX))
    raise AssertionError(f"{service} printed no probe result")


def _host_is_online() -> bool:
    try:
        socket.create_connection((PUBLIC_IP, PUBLIC_PORT), timeout=3).close()
        socket.getaddrinfo(PUBLIC_NAME, None)
    except OSError:
        return False
    return True


@pytest.fixture(scope="module")
def addresses(stack: ComposeStack) -> dict[str, str]:
    proxy = stack.container_networks("docker-proxy")
    db = stack.container_networks("db")
    return {
        "proxy_ip": proxy[stack.network("docker")],
        "db_ip": db[stack.network("data")],
    }


def _proxy_targets(addresses: dict[str, str]) -> list[tuple]:
    return [
        ("proxy_by_name", "tcp", "docker-proxy", PROXY_PORT),
        ("proxy_by_ip", "tcp", addresses["proxy_ip"], PROXY_PORT),
    ]


def _internet_targets() -> list[tuple]:
    return [
        ("internet_tcp", "tcp", PUBLIC_IP, PUBLIC_PORT),
        ("internet_dns", "dns", PUBLIC_NAME, None),
    ]


@pytest.fixture(scope="module")
def control(stack: ComposeStack, addresses) -> dict[str, str]:
    """docker-proxy is reachable from its own network; retried while it starts."""
    for _ in range(10):
        results = run_probe(stack, "control-probe", _proxy_targets(addresses))
        if all(value == "ok" for value in results.values()):
            return results
        time.sleep(1)
    return results


@pytest.fixture(scope="module")
def dbt_probe(stack: ComposeStack, addresses, control) -> dict[str, str]:
    targets = [
        *_proxy_targets(addresses),
        *_internet_targets(),
        ("db_by_name", "tcp", "db", DB_PORT),
        ("db_by_ip", "tcp", addresses["db_ip"], DB_PORT),
    ]
    return run_probe(stack, "dbt-probe", targets)


@pytest.fixture(scope="module")
def ingest_probe(stack: ComposeStack, addresses, control) -> dict[str, str]:
    targets = [
        *_proxy_targets(addresses),
        *_internet_targets(),
        ("db_by_name", "tcp", "db", DB_PORT),
    ]
    return run_probe(stack, "ingest-probe", targets)


@pytest.fixture(scope="module")
def edge_probe(stack: ComposeStack, addresses, control) -> dict[str, str]:
    targets = [
        *_proxy_targets(addresses),
        ("db_by_name", "tcp", "db", DB_PORT),
        ("db_by_ip", "tcp", addresses["db_ip"], DB_PORT),
    ]
    return run_probe(stack, "edge-probe", targets)


def test_control_probe_reaches_docker_proxy_by_name_and_ip(control) -> None:
    assert control == {"proxy_by_name": "ok", "proxy_by_ip": "ok"}


def test_ingest_probe_network_exists(stack: ComposeStack, ingest_probe) -> None:
    """Running ingest-probe made Compose create the project's egress network."""
    names = subprocess.run(
        ["docker", "network", "ls", "--format", "{{.Name}}"],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.split()
    assert stack.network("egress") in names


# dbt worker: data only.


def test_dbt_probe_reaches_db(dbt_probe) -> None:
    assert dbt_probe["db_by_name"] == "ok"


def test_dbt_probe_reaches_db_by_ip(dbt_probe) -> None:
    """Positive control for the edge probe's db-by-IP negative."""
    assert dbt_probe["db_by_ip"] == "ok"


def test_dbt_probe_cannot_reach_docker_proxy_by_name(dbt_probe) -> None:
    assert dbt_probe["proxy_by_name"] != "ok"


def test_dbt_probe_cannot_reach_docker_proxy_by_ip(dbt_probe) -> None:
    assert dbt_probe["proxy_by_ip"] != "ok"


def test_dbt_probe_cannot_reach_internet_by_ip(dbt_probe) -> None:
    assert dbt_probe["internet_tcp"] != "ok"


def test_dbt_probe_cannot_resolve_public_names(dbt_probe) -> None:
    assert dbt_probe["internet_dns"] != "ok"


# Ingestion worker: data and egress.


def test_ingest_probe_reaches_db(ingest_probe) -> None:
    assert ingest_probe["db_by_name"] == "ok"


def test_ingest_probe_cannot_reach_docker_proxy_by_name(ingest_probe) -> None:
    assert ingest_probe["proxy_by_name"] != "ok"


def test_ingest_probe_cannot_reach_docker_proxy_by_ip(ingest_probe) -> None:
    assert ingest_probe["proxy_by_ip"] != "ok"


def test_ingest_probe_reaches_internet(ingest_probe) -> None:
    if not _host_is_online():
        pytest.skip(f"host is offline: cannot reach {PUBLIC_IP}:{PUBLIC_PORT} or resolve names")
    assert ingest_probe["internet_tcp"] == "ok"
    assert ingest_probe["internet_dns"] == "ok"


# frontend: edge only.


def test_edge_probe_cannot_reach_db_by_name(edge_probe) -> None:
    assert edge_probe["db_by_name"] != "ok"


def test_edge_probe_cannot_reach_db_by_ip(edge_probe) -> None:
    assert edge_probe["db_by_ip"] != "ok"


def test_edge_probe_cannot_reach_docker_proxy_by_name(edge_probe) -> None:
    assert edge_probe["proxy_by_name"] != "ok"


def test_edge_probe_cannot_reach_docker_proxy_by_ip(edge_probe) -> None:
    assert edge_probe["proxy_by_ip"] != "ok"

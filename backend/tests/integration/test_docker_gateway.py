"""DockerGateway against the real Docker Engine (IP-0003 T-0005).

Proves the parts the unit fakes cannot: the multiplexed log-frame parsing of
``/containers/{id}/logs?follow=1``, exit codes, kill, label filters, and the
network attributes read from the test project's real ``data`` network. The
host-side test talks to the local Docker socket directly; in the stack, the
backend reaches the same API only through docker-proxy.
"""

from collections.abc import Iterator
from uuid import uuid4

import docker
import pytest

from src.core.docker_gateway import STDERR, STDOUT, DockerGateway
from src.core.orchestrator import LogCapture
from src.core.redaction import Redactor
from tests.integration.conftest import ComposeStack

pytestmark = pytest.mark.integration

IMAGE = "heron-backend:latest"


@pytest.fixture
def gateway(stack: ComposeStack) -> Iterator[DockerGateway]:
    created = DockerGateway(docker.from_env(timeout=30))
    try:
        yield created
    finally:
        created.close()


def _create(gateway: DockerGateway, project: str, code: str) -> str:
    return gateway.create_container(
        {
            "image": IMAGE,
            "command": ["python", "-c", code],
            "labels": {
                "heron.managed": "true",
                "heron.job_run_id": str(uuid4()),
                "heron.compose_project": project,
            },
            "network_disabled": True,
            "detach": True,
            "tty": False,
        }
    )


def test_log_frames_keep_streams_apart_and_lines_whole(gateway) -> None:
    project = f"heron-test-gw-{uuid4().hex[:8]}"
    code = (
        "import sys\n"
        "print('out one', flush=True)\n"
        "sys.stderr.write('err one\\n'); sys.stderr.flush()\n"
        "print('x' * 70000, flush=True)\n"
        "print('{\"heron_result\": 1}', flush=True)\n"
        "sys.exit(3)\n"
    )
    cid = _create(gateway, project, code)
    try:
        assert [c.id for c in gateway.list_managed(project)] == [cid]
        gateway.start(cid)
        capture = LogCapture(Redactor([]))
        streams = set()
        for stream, data in gateway.log_frames(cid):
            streams.add(stream)
            capture.feed(stream, data)
        capture.close()
        assert gateway.wait(cid) == 3
        assert streams == {STDOUT, STDERR}
        lines = capture.take()
        by_stream = {(line["stream"], line["line"][:7]) for line in lines}
        assert {("stdout", "out one"), ("stderr", "err one")} <= by_stream
        assert len(lines) == 4  # the 70,000-character line arrives whole, then is capped
        assert capture.last_stdout == '{"heron_result": 1}'
        info = gateway.inspect(cid)
        assert (info.status, info.exit_code, info.running) == ("exited", 3, False)
    finally:
        gateway.remove(cid)
    assert gateway.inspect(cid) is None
    gateway.remove(cid)  # already gone: no error


def test_kill_reports_whether_it_stopped_a_running_container(gateway) -> None:
    project = f"heron-test-gw-{uuid4().hex[:8]}"
    cid = _create(gateway, project, "import time; time.sleep(60)")
    try:
        gateway.start(cid)
        assert gateway.inspect(cid).running
        assert gateway.kill(cid) is True
        assert gateway.wait(cid) == 137
        assert gateway.kill(cid) is False
    finally:
        gateway.remove(cid)
    assert gateway.kill(cid) is False


def test_test_project_networks_are_found_by_compose_labels(stack, gateway) -> None:
    data = gateway.find_network(stack.project, "data")
    assert data is not None
    assert (data.internal, data.gateway_isolated) == (True, True)
    assert gateway.find_network(stack.project, "no-such-network") is None

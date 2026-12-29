"""Shared Docker SSH preflight.

Only modules with selected Docker-dependent tests start services. An unreachable
service aborts the whole run; unit-only selections do not require Docker.
"""

# monkey patch lovely pytest docker plugin
# lovely-pytest-docker is no longer maintained, so we need to monkey patch it
# to use docker compose instead as docker-compose v1 is no longer part of the
# GitHub Actions runner
import subprocess

import pytest
from lovely.pytest.docker.compose import DockerComposeExecutor

pytest_plugins = ["tests.fixtures.ssh_clients"]


@pytest.fixture(scope="module", autouse=True)
def docker_ssh_preflight(request):
    """Check each selected module's Docker dependencies before any test runs."""
    from tests.fixtures.ssh_clients import _ssh_is_ready

    fixtures = {
        fixture
        for item in request.session.items
        if item.module is request.module
        for fixture in item.fixturenames
    }
    for service in ("ssh_1", "ssh_2", "sftp_1", "sftp_2"):
        if service in fixtures:
            try:
                address = request.getfixturevalue(service)
                host, port = address.rsplit(":", 1)
                if not _ssh_is_ready(host, int(port)):
                    pytest.exit(
                        f"Docker SSH preflight failed for {service} at {address}. "
                        "Stopping the test run before dependent tests execute.",
                        returncode=1,
                    )
            except pytest.exit.Exception:
                raise
            except Exception as error:
                pytest.exit(
                    f"Docker SSH preflight failed for {service}: {error}",
                    returncode=1,
                )


def docker_compose_executor(self, *subcommand):
    command = ["docker", "compose", "--project-directory", self.project_directory]
    for compose_file in self._compose_files:  # pylint: disable=protected-access
        command.append("-f")
        command.append(compose_file)
    command.append("-p")
    command.append(self._project_name)  # pylint: disable=protected-access
    command += subcommand
    return subprocess.check_output(command, text=True)


DockerComposeExecutor.execute = docker_compose_executor

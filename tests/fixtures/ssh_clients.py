# pylint: skip-file
# ruff: noqa
import contextlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import pytest
from pytest_shell import fs

from tests.fixtures.ssh_routing import ROUTES_ENV, routed_connect


@pytest.fixture(scope="session")
def docker_ip():
    """Support both default and explicit Unix Docker sockets in devcontainers."""
    docker_host = os.environ.get("DOCKER_HOST", "").strip()
    if not docker_host or docker_host.startswith("unix://"):
        return "127.0.0.1"
    endpoint = urlsplit(docker_host)
    if endpoint.scheme != "tcp" or not endpoint.hostname:
        raise ValueError(f"Unsupported DOCKER_HOST: {docker_host}")
    return endpoint.hostname


@pytest.fixture(scope="session")
def ssh_hosts():
    """Docker DNS names used by remote peers, independent of worker connectivity."""
    return {name: name for name in ("ssh_1", "ssh_2", "sftp_1", "sftp_2")}


@pytest.fixture(scope="session")
def ssh_connection_routes():
    """Install real SSH endpoint routing in this process and its CLI children."""
    from paramiko import SSHClient

    routes = {}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SSHClient, "connect", routed_connect(SSHClient.connect, routes))
        patch.setenv(ROUTES_ENV, "{}")
        yield routes


def _ssh_is_ready(host, port):
    try:
        with socket.create_connection((host, port), timeout=1) as connection:
            connection.settimeout(1)
            return connection.recv(256).startswith(b"SSH-")
    except OSError:
        return False


def accept_ssh_host_key(address):
    """Populate known_hosts using the same endpoint as the worker connection."""
    host, port = address.rsplit(":", 1)
    ssh_directory = os.path.join(os.path.expanduser("~"), ".ssh")
    known_hosts_file = os.path.join(ssh_directory, "known_hosts")
    subprocess.run(
        [
            "ssh",
            "-p",
            port,
            "-i",
            os.path.join(ssh_directory, "id_rsa"),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=3",
            "-o",
            f"UserKnownHostsFile={known_hosts_file}",
            f"application@{host}",
            "echo",
            "test",
        ],
        check=True,
    )


def accept_sftp_host_key(address):
    """Populate known_hosts through the SFTP subsystem without a remote shell."""
    host, port = address.rsplit(":", 1)
    ssh_directory = os.path.join(os.path.expanduser("~"), ".ssh")
    known_hosts_file = os.path.join(ssh_directory, "known_hosts")
    subprocess.run(
        [
            "sftp",
            "-P",
            port,
            "-i",
            os.path.join(ssh_directory, "id_rsa"),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectTimeout=3",
            "-o",
            f"UserKnownHostsFile={known_hosts_file}",
            f"application@{host}",
        ],
        input="quit\n",
        text=True,
        check=True,
    )


@pytest.fixture(scope="session")
def ssh_test_home():
    """Isolate SSH keys and known_hosts from the user's home directory."""
    docker_config = os.environ.get("DOCKER_CONFIG")
    if not docker_config:
        docker_config = os.path.join(os.path.expanduser("~"), ".docker")

    with tempfile.TemporaryDirectory(prefix="otf-ssh-test-home-") as home:
        patch = pytest.MonkeyPatch()
        patch.setenv("HOME", home)
        patch.setenv("DOCKER_CONFIG", docker_config)
        try:
            yield home
        finally:
            patch.undo()


def _docker_ssh_endpoint(docker_services, service, routes):
    """Prefer published ports; use the bridge address when running on its network."""
    try:
        docker_services.start(service)
        port = docker_services.port_for(service, 22)
        container_id = docker_services._docker_compose.execute(
            "ps", "-q", service
        ).strip()
        addresses = subprocess.check_output(
            [
                "docker",
                "inspect",
                "--format",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}",
                container_id,
            ],
            text=True,
            stderr=subprocess.STDOUT,
        ).split()
    except Exception as error:
        pytest.exit(f"Docker SSH preflight failed for {service}: {error}", returncode=1)

    candidates = [(docker_services.docker_ip, port)]
    candidates.extend((address, 22) for address in addresses)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        for host, port in candidates:
            if _ssh_is_ready(host, port):
                for name in (service, *addresses):
                    routes[name] = (host, port)
                os.environ[ROUTES_ENV] = json.dumps(routes)
                return f"{host}:{port}"
        time.sleep(0.1)
    attempted = ", ".join(f"{host}:{port}" for host, port in candidates)
    pytest.exit(
        f"Docker SSH preflight failed for {service}; no SSH banner at {attempted}. "
        "Stopping the test run before dependent tests execute.",
        returncode=1,
    )


@pytest.fixture(scope="function")
def env_vars() -> None:
    # Ensure all custom env vars are
    if "OTF_LOG_DIRECTORY" in os.environ:
        del os.environ["OTF_LOG_DIRECTORY"]
    if "OTF_LOG_RUN_PREFIX" in os.environ:
        del os.environ["OTF_LOG_RUN_PREFIX"]
    if "OTF_RUN_ID" in os.environ:
        del os.environ["OTF_RUN_ID"]
    if "OTF_NO_LOG" in os.environ:
        del os.environ["OTF_NO_LOG"]
    if "OTF_STALE_RUNNING_LOG_SECONDS" in os.environ:
        del os.environ["OTF_STALE_RUNNING_LOG_SECONDS"]

    # We're using the proper config file for this, so we need to make sure something exist in /tmp/variable_lookup.txt
    fs.create_files(
        [
            {"/tmp/variable_lookup.txt": {"content": "test1234"}},
            {"/tmp/public_key_1.txt": {"content": "test1234"}},
            {"/tmp/public_key_2.txt": {"content": "test1234"}},
            {"/tmp/private_key_1.txt": {"content": "test1234"}},
            {"/tmp/private_key_2.txt": {"content": "test1234"}},
        ]
    )


@pytest.fixture(scope="session")
def root_dir() -> str:
    # Get current working directory
    return os.path.join(os.getcwd(), "test")


@pytest.fixture(scope="session")
def top_level_root_dir() -> str:
    # Get current working directory
    return os.getcwd()


@pytest.fixture(scope="session")
def docker_compose_files(root_dir) -> list[str]:
    """Get the docker-compose.yml absolute path."""
    return [
        f"{root_dir}/docker-compose.yml",
    ]


@pytest.fixture(scope="session")
def ssh_1(docker_services, ssh_connection_routes, ssh_test_home) -> str:
    return _docker_ssh_endpoint(docker_services, "ssh_1", ssh_connection_routes)


@pytest.fixture(scope="session")
def ssh_2(docker_services, ssh_connection_routes, ssh_test_home) -> str:
    return _docker_ssh_endpoint(docker_services, "ssh_2", ssh_connection_routes)


@pytest.fixture(scope="session")
def sftp_1(docker_services, ssh_connection_routes, ssh_test_home) -> str:
    return _docker_ssh_endpoint(docker_services, "sftp_1", ssh_connection_routes)


@pytest.fixture(scope="session")
def sftp_2(docker_services, ssh_connection_routes, ssh_test_home) -> str:
    return _docker_ssh_endpoint(docker_services, "sftp_2", ssh_connection_routes)


@pytest.fixture(scope="session")
def test_directories(root_dir) -> None:
    # Get the root directory of the project

    hosts = ["1", "2"]
    protocols = ["ssh", "sftp"]
    # Create the directory structure
    structure = []
    for host in hosts:
        for protocol in protocols:
            structure.append(f"{root_dir}/testFiles/{protocol}_{host}")
            structure.append(f"{root_dir}/testFiles/{protocol}_{host}/ssh")
            structure.append(f"{root_dir}/testFiles/{protocol}_{host}/dest")
            structure.append(f"{root_dir}/testFiles/{protocol}_{host}/archive")

    fs.create_files(structure)


@pytest.fixture(scope="session")
def setup_ssh_keys(docker_services, root_dir, test_directories, ssh_1, ssh_2) -> None:
    # Run command locally
    # if ssh key doesn't exist yet
    ssh_private_key_file = f"{root_dir}/testFiles/id_rsa"
    # Load the ssh key and validate it
    from paramiko import RSAKey

    key = None
    with contextlib.suppress(Exception):
        key = RSAKey.from_private_key_file(ssh_private_key_file)

    if not os.path.isfile(ssh_private_key_file) or not key:
        # If it exists, delete it first
        if os.path.isfile(ssh_private_key_file):
            os.remove(ssh_private_key_file)
        # Generate the key
        subprocess.run(
            ["ssh-keygen", "-t", "rsa", "-N", "", "-f", ssh_private_key_file]
        ).returncode

    # Copy the file into the ssh directory for each host
    for i in ["1", "2"]:
        shutil.copy(ssh_private_key_file, f"{root_dir}/testFiles/ssh_{i}/ssh/id_rsa")
        shutil.copy(
            f"{root_dir}/testFiles/id_rsa.pub",
            f"{root_dir}/testFiles/ssh_{i}/ssh/authorized_keys",
        )

    # Copy the file into the ssh directory on this host
    # Current user's home directory
    home_dir = os.path.expanduser("~")
    # Make the .ssh directory if it doesn't exist
    if not os.path.isdir(f"{home_dir}/.ssh"):
        os.mkdir(f"{home_dir}/.ssh")

    shutil.copy(ssh_private_key_file, f"{home_dir}/.ssh/id_rsa")

    # Run the docker exec command to create the user
    # Get the current uid for the running process
    uid = str(os.getuid())
    # commands to run
    commands = [
        ("usermod", "-G", "operator", "-a", "application", "-u", uid),
        ("mkdir", "-p", "/home/application/.ssh"),
        ("cp", "/tmp/testFiles/ssh/id_rsa", "/home/application/.ssh"),
        (
            "cp",
            "/tmp/testFiles/ssh/authorized_keys",
            "/home/application/.ssh/authorized_keys",
        ),
        ("chown", "-R", "application", "/home/application/.ssh"),
        ("chmod", "-R", "700", "/home/application/.ssh"),
        ("chown", "-R", "application", "/tmp/testFiles"),
    ]
    for host in ["ssh_1", "ssh_2"]:
        for command in commands:
            docker_services.execute(host, *command)


@pytest.fixture(scope="session")
def ssh_key_file(setup_ssh_keys):
    home_dir = os.path.expanduser("~")

    key = None
    with open(f"{home_dir}/.ssh/id_rsa") as file:
        key = file.read()

    return key


@pytest.fixture(scope="session")
def setup_sftp_keys(
    docker_services, root_dir, test_directories, sftp_1, sftp_2
) -> None:
    # Run command locally
    # if ssh key doesn't exist yet
    ssh_private_key_file = f"{root_dir}/testFiles/id_rsa"
    # Load the ssh key and validate it
    from paramiko import RSAKey

    key = None
    with contextlib.suppress(Exception):
        key = RSAKey.from_private_key_file(ssh_private_key_file)

    if not os.path.isfile(ssh_private_key_file) or not key:
        # If it exists, delete it first
        if os.path.isfile(ssh_private_key_file):
            os.remove(ssh_private_key_file)
        # Generate the key
        subprocess.run(
            ["ssh-keygen", "-t", "rsa", "-N", "", "-f", ssh_private_key_file]
        ).returncode

    # Copy the file into the ssh directory for each host
    for i in ["1", "2"]:
        shutil.copy(ssh_private_key_file, f"{root_dir}/testFiles/sftp_{i}/ssh/id_rsa")
        shutil.copy(
            f"{root_dir}/testFiles/id_rsa.pub",
            f"{root_dir}/testFiles/sftp_{i}/ssh/authorized_keys",
        )

    # Copy the file into the ssh directory on this host
    # Current user's home directory
    home_dir = os.path.expanduser("~")
    # Make the .ssh directory if it doesn't exist
    if not os.path.isdir(f"{home_dir}/.ssh"):
        os.mkdir(f"{home_dir}/.ssh")

    shutil.copy(ssh_private_key_file, f"{home_dir}/.ssh/id_rsa")

    # Run the docker exec command to create the user
    # Get the current uid for the running process
    uid = str(os.getuid())
    # commands to run
    commands = [
        ("usermod", "-G", "operator", "-a", "application", "-u", uid),
        ("mkdir", "-p", "/home/application/.ssh"),
        ("cp", "/home/application/testFiles/ssh/id_rsa", "/home/application/.ssh"),
        (
            "cp",
            "/home/application/testFiles/ssh/authorized_keys",
            "/home/application/.ssh/authorized_keys",
        ),
        ("chown", "-R", "application", "/home/application/.ssh"),
        ("chmod", "-R", "700", "/home/application/.ssh"),
        ("mkdir", "-p", "/sftp/application"),
    ]
    for host in ["sftp_1", "sftp_2"]:
        for command in commands:
            docker_services.execute(host, *command)


@pytest.fixture(scope="session")
def sftp_key_file(setup_sftp_keys):
    home_dir = os.path.expanduser("~")

    key = None
    with open(f"{home_dir}/.ssh/id_rsa") as file:
        key = file.read()

    return key

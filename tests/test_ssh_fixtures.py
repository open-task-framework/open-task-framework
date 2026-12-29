"""Regression tests for Docker SSH routing and fail-fast connectivity checks."""

import json
import os
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from lovely.pytest.docker.compose import DockerComposeExecutor, Services
from paramiko import (
    AutoAddPolicy,
    RSAKey,
    ServerInterface,
    SFTPServer,
    SSHClient,
    Transport,
)
from paramiko.common import AUTH_FAILED, AUTH_SUCCESSFUL

from tests.conftest import docker_ssh_preflight
from tests.fixtures import ssh_clients
from tests.fixtures.ssh_routing import ROUTES_ENV, routed_connect


def test_compose_executor_keeps_warnings_out_of_machine_readable_output(
    monkeypatch, tmp_path, capfd
):
    docker = tmp_path / "docker"
    docker.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "print('compose warning', file=sys.stderr)\n"
        "if sys.argv[-1] == 'fail':\n"
        "    sys.exit(2)\n"
        "print('127.0.0.1:2221' if 'port' in sys.argv else 'container-id')\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    compose_file = str(tmp_path / "docker-compose.yml")
    executor = DockerComposeExecutor([compose_file], "test")
    services = Services([compose_file], "127.0.0.1", "test")

    assert executor.execute("ps", "-q", "ssh_1").strip() == "container-id"
    assert services.port_for("ssh_1", 22) == 2221
    with pytest.raises(subprocess.CalledProcessError):
        executor.execute("fail")
    assert capfd.readouterr().err.count("compose warning") == 3


@pytest.mark.parametrize(
    ("docker_host", "expected"),
    [
        ("", "127.0.0.1"),
        ("unix:///var/run/docker.sock", "127.0.0.1"),
        ("tcp://docker:2375", "docker"),
    ],
)
def test_docker_host_supports_local_and_devcontainer_sockets(
    monkeypatch, docker_host, expected
):
    monkeypatch.setenv("DOCKER_HOST", docker_host)
    assert ssh_clients.docker_ip.__wrapped__() == expected


def test_routes_each_host_without_changing_options():
    connect = Mock(return_value="connected")
    client = object()
    routes = {"ssh_1": ("127.0.0.1", 2221), "ssh_2": ("127.0.0.1", 2222)}
    routed = routed_connect(connect, routes)

    assert routed(client, "ssh_1", username="application", timeout=3) == "connected"
    routed(client, hostname="ssh_2", port=22, username="application")
    assert connect.call_args_list[0].args == (client, "127.0.0.1", 2221)
    assert connect.call_args_list[0].kwargs == {"username": "application", "timeout": 3}
    assert connect.call_args_list[1].args == (client, "127.0.0.1", 2222)

    routed(client, "ssh_1", 1234)
    assert connect.call_args.args == (client, "ssh_1", 1234)
    routed(client, "unrelated-host")
    assert connect.call_args.args == (client, "unrelated-host", 22)


@pytest.mark.parametrize("in_subprocess", [False, True])
def test_routing_establishes_a_real_ssh_connection(
    monkeypatch, tmp_path, in_subprocess
):
    class PasswordServer(ServerInterface):
        def check_auth_password(self, username, password):
            return (
                AUTH_SUCCESSFUL
                if (username, password) == ("application", "test")
                else AUTH_FAILED
            )

    errors = []
    finished = threading.Event()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        port = listener.getsockname()[1]
        key = RSAKey.generate(1024)

        def serve():
            try:
                connection, _ = listener.accept()
                with Transport(connection) as transport:
                    transport.add_server_key(key)
                    transport.start_server(server=PasswordServer())
                    finished.wait(5)
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            routes = {"ssh_1": ("127.0.0.1", port)}
            if in_subprocess:
                script = tmp_path / "connect.py"
                script.write_text(
                    "from paramiko import AutoAddPolicy, SSHClient\n"
                    "with SSHClient() as client:\n"
                    "    client.set_missing_host_key_policy(AutoAddPolicy())\n"
                    "    client.connect('ssh_1', username='application', "
                    "password='test', allow_agent=False, look_for_keys=False, timeout=3)\n"
                    "    assert client.get_transport().is_authenticated()\n",
                    encoding="utf-8",
                )
                monkeypatch.setenv(ROUTES_ENV, json.dumps(routes))
                subprocess.run(
                    [sys.executable, "-m", "tests.fixtures.ssh_routing", str(script)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            else:
                monkeypatch.setattr(
                    SSHClient,
                    "connect",
                    routed_connect(SSHClient.connect, routes),
                )
                with SSHClient() as client:
                    client.set_missing_host_key_policy(AutoAddPolicy())
                    client.connect(
                        "ssh_1",
                        username="application",
                        password="test",
                        allow_agent=False,
                        look_for_keys=False,
                        timeout=3,
                    )
                    assert client.get_transport().is_authenticated()
        finally:
            finished.set()
            thread.join(timeout=6)
        assert not thread.is_alive()
        assert not errors


@pytest.mark.parametrize(
    "accept_host_key",
    [ssh_clients.accept_ssh_host_key, ssh_clients.accept_sftp_host_key],
)
def test_host_key_acceptance_uses_isolated_home_identity(
    monkeypatch, tmp_path, accept_host_key
):
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir(mode=0o700)
    identity = RSAKey.generate(2048)
    identity_file = ssh_dir / "id_rsa"
    identity.write_private_key_file(str(identity_file))
    identity_file.chmod(0o600)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    exec_requested = threading.Event()
    finished = threading.Event()
    errors = []
    authenticated = []

    class PublicKeyServer(ServerInterface):
        def get_allowed_auths(self, _username):
            return "publickey"

        def check_auth_publickey(self, username, key):
            if username == "application" and key == identity:
                authenticated.append(username)
                return AUTH_SUCCESSFUL
            return AUTH_FAILED

        def check_channel_request(self, kind, _chanid):
            return 0 if kind == "session" else 1

        def check_channel_exec_request(self, _channel, _command):
            exec_requested.set()
            return True

    host_key = RSAKey.generate(2048)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        port = listener.getsockname()[1]

        def serve():
            try:
                connection, _ = listener.accept()
                with Transport(connection) as transport:
                    transport.add_server_key(host_key)
                    transport.set_subsystem_handler("sftp", SFTPServer)
                    transport.start_server(server=PublicKeyServer())
                    channel = transport.accept(timeout=5)
                    if channel is not None:
                        if accept_host_key is ssh_clients.accept_ssh_host_key:
                            if exec_requested.wait(5):
                                channel.send(b"test\n")
                                channel.send_exit_status(0)
                                channel.close()
                        finished.wait(5)
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=serve)
        thread.start()
        try:
            accept_host_key(f"127.0.0.1:{port}")
        finally:
            finished.set()
            thread.join(timeout=6)
        assert not thread.is_alive()
        assert not errors
        assert authenticated
        with SSHClient() as client:
            client.load_host_keys(str(ssh_dir / "known_hosts"))
            assert client.get_host_keys()[f"[127.0.0.1]:{port}"]["ssh-rsa"] == host_key


@pytest.mark.parametrize("published_reachable", [True, False])
def test_endpoint_selects_published_or_bridge_address(monkeypatch, published_reachable):
    services = SimpleNamespace(
        start=Mock(),
        port_for=Mock(return_value=2221),
        docker_ip="127.0.0.1",
        _docker_compose=SimpleNamespace(execute=Mock(return_value="container-id")),
    )
    monkeypatch.setattr(subprocess, "check_output", Mock(return_value="172.16.0.11 "))
    monkeypatch.setattr(
        ssh_clients,
        "_ssh_is_ready",
        lambda host, _port: published_reachable or host == "172.16.0.11",
    )
    monkeypatch.setenv(ROUTES_ENV, "{}")
    routes = {}
    address = ssh_clients._docker_ssh_endpoint(services, "ssh_1", routes)
    endpoint = ("127.0.0.1", 2221) if published_reachable else ("172.16.0.11", 22)
    assert address == f"{endpoint[0]}:{endpoint[1]}"
    assert routes == {"ssh_1": endpoint, "172.16.0.11": endpoint}
    assert json.loads(os.environ[ROUTES_ENV])["ssh_1"] == list(endpoint)


def test_unreachable_endpoint_aborts_run(monkeypatch):
    services = SimpleNamespace(
        start=Mock(),
        port_for=Mock(return_value=2221),
        docker_ip="127.0.0.1",
        _docker_compose=SimpleNamespace(execute=Mock(return_value="container-id")),
    )
    monkeypatch.setattr(subprocess, "check_output", Mock(return_value="172.16.0.11 "))
    monkeypatch.setattr(ssh_clients, "_ssh_is_ready", Mock(return_value=False))
    monkeypatch.setattr(ssh_clients.time, "monotonic", Mock(side_effect=[0, 31]))

    with pytest.raises(pytest.exit.Exception, match="no SSH banner") as error:
        ssh_clients._docker_ssh_endpoint(services, "ssh_1", {})
    assert error.value.returncode == 1


def test_preflight_checks_selected_module_before_tests():
    module = object()
    request = SimpleNamespace(
        module=module,
        session=SimpleNamespace(
            items=[
                SimpleNamespace(module=module, fixturenames=[]),
                SimpleNamespace(module=module, fixturenames=["ssh_1", "ssh_2"]),
                SimpleNamespace(module=object(), fixturenames=["sftp_1"]),
            ]
        ),
        getfixturevalue=Mock(side_effect=pytest.exit.Exception("unreachable", 1)),
    )
    with pytest.raises(pytest.exit.Exception, match="unreachable"):
        docker_ssh_preflight.__wrapped__(request)
    request.getfixturevalue.assert_called_once_with("ssh_1")


def test_preflight_rechecks_cached_endpoints_for_each_module(monkeypatch):
    module = object()
    request = SimpleNamespace(
        module=module,
        session=SimpleNamespace(
            items=[
                SimpleNamespace(module=module, fixturenames=["ssh_1", "ssh_2"]),
            ]
        ),
        getfixturevalue=Mock(return_value="127.0.0.1:2221"),
    )
    monkeypatch.setattr(ssh_clients, "_ssh_is_ready", Mock(return_value=False))
    with pytest.raises(pytest.exit.Exception, match="ssh_1 at 127.0.0.1:2221"):
        docker_ssh_preflight.__wrapped__(request)
    request.getfixturevalue.assert_called_once_with("ssh_1")


def test_pytest_aborts_before_running_tests_in_unreachable_module(tmp_path):
    (tmp_path / "conftest.py").write_text(
        "import pytest\n"
        "from tests.conftest import docker_ssh_preflight\n"
        "@pytest.fixture(scope='session')\n"
        "def ssh_1():\n"
        "    pytest.exit('SSH preflight: unreachable', returncode=1)\n",
        encoding="utf-8",
    )
    sentinel = tmp_path / "test-ran"
    test_file = tmp_path / "test_unreachable.py"
    test_file.write_text(
        "from pathlib import Path\n"
        "def test_first():\n"
        f"    Path({str(sentinel)!r}).touch()\n"
        "def test_second(ssh_1):\n"
        "    raise AssertionError('must not run')\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-q"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "SSH preflight: unreachable" in result.stdout + result.stderr
    assert not sentinel.exists()


def test_cli_launcher_installs_routing_and_preserves_arguments(tmp_path, monkeypatch):
    script = tmp_path / "check_routes.py"
    script.write_text(
        "import sys\n"
        "from paramiko import SSHClient\n"
        "assert hasattr(SSHClient.connect, '__wrapped__')\n"
        "assert sys.argv[1:] == ['--example', 'value']\n"
        "print('routing installed')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(ROUTES_ENV, json.dumps({"ssh_1": ["127.0.0.1", 2221]}))
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.fixtures.ssh_routing",
            str(script),
            "--example",
            "value",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "routing installed"

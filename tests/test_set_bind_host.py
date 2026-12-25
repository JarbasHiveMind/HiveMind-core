"""The bind command persists addresses without enabling or resetting transports."""
import json
import errno
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from json_database import JsonStorageXDG

from hivemind_core.config import get_server_config
from hivemind_core.scripts import hmcore_cmds


@pytest.fixture
def server_file():
    path = Path(os.environ["XDG_CONFIG_HOME"]) / "hivemind-core" / "server.json"
    path.parent.mkdir(parents=True)
    return path


def invoke(host="127.0.0.1", *, force=False):
    return CliRunner().invoke(hmcore_cmds, ["set-bind-host", *(["--force"] if force else []), host])


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("host,family", [("10.99.99.99", socket.AF_INET),
                                        ("2001:db8::1", socket.AF_INET6)])
def test_unavailable_address_does_not_change_config(server_file, monkeypatch, existing, host, family):
    original = '{"network_protocol": {"hivemind-websocket-plugin": {}}}'
    if existing:
        server_file.write_text(original)
    sockets = []

    class UnavailableSocket:
        closed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

        def bind(self, endpoint):
            assert endpoint == (host, 0)
            raise OSError(errno.EADDRNOTAVAIL, "Cannot assign requested address")

    def make_socket(actual_family, kind):
        assert actual_family == family
        assert kind == socket.SOCK_STREAM
        probe = UnavailableSocket()
        sockets.append(probe)
        return probe

    monkeypatch.setattr(socket, "socket", make_socket)
    result = invoke(host)

    assert result.exit_code != 0
    assert "Cannot bind to" in result.output
    assert "--force" in result.output
    assert sockets and sockets[0].closed
    if existing:
        assert server_file.read_text() == original
    else:
        assert not server_file.exists()


def test_ipv4_mapped_address_is_saved_as_ipv4(server_file):
    """Listeners open IPv6 sockets with IPV6_V6ONLY, which cannot bind a mapped address."""
    result = invoke("::ffff:127.0.0.1")

    assert result.exit_code == 0, result.output
    protocols = json.loads(server_file.read_text())["network_protocol"]
    assert protocols
    assert all(settings["host"] == "127.0.0.1" for settings in protocols.values())


def test_link_local_probe_keeps_the_scope(server_file, monkeypatch):
    """A (host, port) pair binds with scope 0, which Linux refuses for fe80::/10."""
    resolved = ("fe80::1", 0, 0, 7)
    endpoints = []

    class Probe:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def bind(self, endpoint):
            endpoints.append(endpoint)

    monkeypatch.setattr(socket, "socket", lambda family, kind: Probe())
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", resolved)])
    result = invoke("fe80::1%eth0")

    assert result.exit_code == 0, result.output
    assert endpoints == [resolved]


def test_force_skips_probe_and_saves_future_address(server_file, monkeypatch):
    def unexpected_probe(*args, **kwargs):
        raise AssertionError("--force must not open a probe socket")

    monkeypatch.setattr(socket, "socket", unexpected_probe)
    result = invoke("10.99.99.99", force=True)

    assert result.exit_code == 0, result.output
    protocols = json.loads(server_file.read_text())["network_protocol"]
    assert protocols
    assert all(settings["host"] == "10.99.99.99" for settings in protocols.values())


def test_force_still_rejects_invalid_address(server_file):
    result = invoke("10.2.0.0/16", force=True)

    assert result.exit_code != 0
    assert "use a local IPv4 or IPv6 address" in result.output
    assert not server_file.exists()


@pytest.mark.parametrize("installed", [{"hivemind-websocket-plugin": object()},
                                       {"hivemind-websocket-plugin": object(),
                                        "hivemind-http-plugin": object()}])
def test_missing_transport_map_uses_defaults_without_backfilling(server_file, monkeypatch, installed):
    original = {"presence": {"enabled": False}}
    server_file.write_text(json.dumps(original))
    monkeypatch.setattr("hivemind_core.config.find_plugins", lambda *args: installed)

    result = invoke()

    assert result.exit_code == 0, result.output
    written = json.loads(server_file.read_text())
    protocols = written.pop("network_protocol")
    assert written == original
    assert set(protocols) == set(installed)
    assert all(settings["host"] == "127.0.0.1" for settings in protocols.values())
    assert protocols["hivemind-websocket-plugin"]["port"] == 5678


@pytest.mark.parametrize("comment", ["// server for the garage, do not expose", "# keep private"])
def test_commented_minimal_config_warns_without_pinning_defaults(server_file, comment):
    server_file.write_text('{\n  ' + comment + '\n  "network_protocol": '
                           '{"hivemind-websocket-plugin": {"host": "0.0.0.0", "port": 5678}}\n}')

    result = invoke()

    assert result.exit_code == 0, result.output
    assert "removes its JSON comments" in result.stderr
    assert str(server_file) in result.stderr
    assert json.loads(server_file.read_text()) == {"network_protocol": {
        "hivemind-websocket-plugin": {"host": "127.0.0.1", "port": 5678}}}


def test_comment_like_strings_do_not_trigger_warning(server_file):
    original = {"network_protocol": {"hivemind-websocket-plugin": {}},
                "note": "// not a comment", "url": "https://example.com/#fragment"}
    server_file.write_text(json.dumps(original, indent=2))

    result = invoke()

    assert result.exit_code == 0, result.output
    assert "removes its JSON comments" not in result.stderr
    written = json.loads(server_file.read_text())
    assert written["note"] == original["note"]
    assert written["url"] == original["url"]


def test_updates_both_listeners_and_preserves_other_settings(server_file):
    original = {
        "network_protocol": {
            "hivemind-websocket-plugin": {
                "host": "0.0.0.0", "port": 6000, "ssl": True,
                "cert_dir": "/certs", "cert_name": "private",
            },
            "hivemind-http-plugin": {"host": "0.0.0.0", "port": 6001},
            "custom-transport": {"host": "127.0.0.1", "port": 7000},
        },
        "agent_protocol": {
            "module": "hivemind-ovos-agent-plugin",
            "hivemind-ovos-agent-plugin": {"host": "127.0.0.1", "port": 8181},
        },
        "upstream": {"enabled": False, "host": "10.3.0.1"},
        "database": {"module": "custom-db", "custom-db": {"secret": "kept"}},
        "operator_setting": {"value": "kept"},
    }
    server_file.write_text(json.dumps(original))
    expected_config = json.loads(json.dumps(original))

    result = invoke()

    assert result.exit_code == 0, result.output
    assert "Restart hivemind-core to apply it." in result.output
    expected = expected_config["network_protocol"]
    for name in ("hivemind-websocket-plugin", "hivemind-http-plugin"):
        expected[name]["host"] = "127.0.0.1"
    written = json.loads(server_file.read_text())
    assert written == expected_config
    assert get_server_config()["network_protocol"] == expected

    assert invoke().exit_code == 0
    assert json.loads(server_file.read_text()) == written


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "2001:db8::1"])
@pytest.mark.parametrize("transport", ["hivemind-websocket-plugin", "hivemind-http-plugin"])
def test_changes_only_enabled_listener(server_file, host, transport):
    server_file.write_text(json.dumps({"network_protocol": {transport: {"port": 6000}}}))

    result = invoke(host, force=True)

    assert result.exit_code == 0, result.output
    assert json.loads(server_file.read_text())["network_protocol"] == {
        transport: {"host": host, "port": 6000}}


def test_first_run_uses_installed_transport_defaults(server_file):
    result = invoke()

    assert result.exit_code == 0, result.output
    protocols = get_server_config()["network_protocol"]
    assert protocols["hivemind-websocket-plugin"]["host"] == "127.0.0.1"
    assert protocols["hivemind-websocket-plugin"]["port"] == 5678
    assert all(settings["host"] == "127.0.0.1" for settings in protocols.values())


@pytest.mark.parametrize("host", ["", "10.2.0.0/16", "10.2.x.x", "10.2.0.1:5678",
                                  "http://10.2.0.1", "999.1.1.1", "localhost"])
def test_invalid_address_does_not_create_config(server_file, host):
    result = invoke(host)

    assert result.exit_code != 0
    assert "use a local IPv4 or IPv6 address" in result.output
    assert not server_file.exists()


@pytest.mark.parametrize("protocols", [{}, {"custom-transport": {"host": "0.0.0.0"}}])
def test_no_enabled_builtin_listener_leaves_config_untouched(server_file, protocols):
    original = json.dumps({"network_protocol": protocols})
    server_file.write_text(original)

    result = invoke()

    assert result.exit_code != 0
    assert "No HTTP or WebSocket listener is enabled" in result.output
    assert server_file.read_text() == original


@pytest.mark.parametrize("invalid", [None, "0.0.0.0", []])
def test_malformed_listener_does_not_partially_update_config(server_file, invalid):
    original = json.dumps({"network_protocol": {
        "hivemind-websocket-plugin": {"host": "0.0.0.0"},
        "hivemind-http-plugin": invalid,
    }})
    server_file.write_text(original)

    result = invoke()

    assert result.exit_code != 0
    assert "must be a JSON object" in result.output
    assert server_file.read_text() == original


def test_invalid_json_is_preserved(server_file):
    original = '{"network_protocol": '
    server_file.write_text(original)

    result = invoke()

    assert result.exit_code != 0
    assert "not valid JSON" in result.output
    assert server_file.read_text() == original


@pytest.mark.parametrize("body", [{"network_protocol": None},
                                  {"network_protocol": []},
                                  {"network_protocol": "0.0.0.0"}])
def test_malformed_transport_map_is_preserved(server_file, body):
    original = json.dumps(body)
    server_file.write_text(original)

    result = invoke()

    assert result.exit_code != 0
    assert "network_protocol must be a JSON object" in result.output
    assert server_file.read_text() == original


def test_first_run_never_saves_wildcard_defaults(server_file, monkeypatch):
    store = JsonStorageXDG.store

    def save_then_interrupt(db, *args, **kwargs):
        store(db, *args, **kwargs)
        raise OSError("interrupted after first save")

    monkeypatch.setattr(JsonStorageXDG, "store", save_then_interrupt)
    result = invoke()

    assert result.exit_code != 0
    protocols = json.loads(server_file.read_text())["network_protocol"]
    assert protocols
    assert all(settings["host"] == "127.0.0.1" for settings in protocols.values())


def test_first_run_save_failure_leaves_no_config(server_file, monkeypatch):
    def deny_write(*args, **kwargs):
        raise PermissionError("read-only config directory")

    monkeypatch.setattr(JsonStorageXDG, "store", deny_write)
    result = invoke()

    assert result.exit_code != 0
    assert "Could not save" in result.output
    assert str(server_file) in result.output
    assert not server_file.exists()


@pytest.mark.parametrize("existing", [False, True])
def test_concurrent_edit_is_preserved(server_file, monkeypatch, existing):
    if existing:
        server_file.write_text(json.dumps({"network_protocol": {
            "hivemind-websocket-plugin": {"host": "0.0.0.0"}}}))
    edited = json.dumps({"network_protocol": {
        "hivemind-websocket-plugin": {"host": "127.0.0.1", "ssl": True}}})
    init_storage = JsonStorageXDG.__init__

    def read_then_edit(db, *args, **kwargs):
        init_storage(db, *args, **kwargs)
        server_file.write_text(edited)

    monkeypatch.setattr(JsonStorageXDG, "__init__", read_then_edit)
    result = invoke()

    assert result.exit_code != 0
    assert "changed while editing" in result.output
    assert server_file.read_text() == edited


def test_write_failure_reports_path_and_preserves_config(server_file, monkeypatch):
    original = json.dumps({"network_protocol": {"hivemind-websocket-plugin": {}}})
    server_file.write_text(original)

    def deny_write(*args, **kwargs):
        raise PermissionError("read-only config directory")

    monkeypatch.setattr(JsonStorageXDG, "store", deny_write)
    result = invoke()

    assert result.exit_code != 0
    assert "Could not save" in result.output
    assert str(server_file) in result.output
    assert server_file.read_text() == original


@pytest.mark.skipif(sys.platform != "linux", reason="uses RLIMIT_FSIZE to interrupt a write")
def test_save_interrupted_partway_preserves_config(server_file):
    original = json.dumps({"network_protocol": {"hivemind-websocket-plugin": {}},
                           "notes": ["x" * 80] * 200})
    server_file.write_text(original)
    script = (
        "import resource, signal\n"
        "from hivemind_core.scripts import hmcore_cmds\n"
        "signal.signal(signal.SIGXFSZ, signal.SIG_IGN)\n"
        "resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))\n"
        "hmcore_cmds(['set-bind-host', '--force', '127.0.0.2'])\n"
    )
    result = subprocess.run([sys.executable, "-B", "-c", script],
                            capture_output=True, text=True, timeout=120)

    assert result.returncode != 0
    assert "Could not save" in result.stderr, result.stderr
    assert server_file.read_text() == original

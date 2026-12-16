"""The bind command persists addresses without enabling or resetting transports."""
import json
import os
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


def invoke(host="10.2.0.1"):
    return CliRunner().invoke(hmcore_cmds, ["set-bind-host", host])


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
    assert "Restart the hub" in result.output
    expected = expected_config["network_protocol"]
    for name in ("hivemind-websocket-plugin", "hivemind-http-plugin"):
        expected[name]["host"] = "10.2.0.1"
    written = json.loads(server_file.read_text())
    assert written == expected_config
    assert get_server_config()["network_protocol"] == expected

    assert invoke().exit_code == 0
    assert json.loads(server_file.read_text()) == written


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "2001:db8::1"])
@pytest.mark.parametrize("transport", ["hivemind-websocket-plugin", "hivemind-http-plugin"])
def test_changes_only_enabled_listener(server_file, host, transport):
    server_file.write_text(json.dumps({"network_protocol": {transport: {"port": 6000}}}))

    result = invoke(host)

    assert result.exit_code == 0, result.output
    assert json.loads(server_file.read_text())["network_protocol"] == {
        transport: {"host": host, "port": 6000}}


def test_first_run_uses_installed_transport_defaults(server_file):
    result = invoke()

    assert result.exit_code == 0, result.output
    protocols = get_server_config()["network_protocol"]
    assert protocols["hivemind-websocket-plugin"]["host"] == "10.2.0.1"
    assert protocols["hivemind-websocket-plugin"]["port"] == 5678
    assert all(settings["host"] == "10.2.0.1" for settings in protocols.values())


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


@pytest.mark.parametrize("body", [{}, {"network_protocol": None},
                                  {"network_protocol": []},
                                  {"network_protocol": "0.0.0.0"}])
def test_missing_or_malformed_transport_map_is_preserved(server_file, body):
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
    assert all(settings["host"] == "10.2.0.1" for settings in protocols.values())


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

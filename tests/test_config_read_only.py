"""A command that only reads never writes server.json.

``get_server_config`` used to save the file when it was missing, or when it
had no ``network_protocol`` block. A read command then added a default block
to the operator's file, reformatted it, dropped its comments, or failed on a
read-only file.
"""
import json
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner
from ovos_utils.xdg_utils import xdg_config_home

from hivemind_core import config
from hivemind_core.scripts import hmcore_cmds
from hivemind_core.service import HiveMindService

KEY = "0123456789abcdef0123456789abcdef"

FILES = {
    "missing": None,
    "no network_protocol": '// mine\n{"zzz_unknown": 1, "min_password_bits": 41}\n',
    "null network_protocol": '{"network_protocol": null}\n',
}

COMMANDS = [
    ["print-config"],
    ["list-clients"],
    ["policy", "list"],
    ["policy", "test", KEY, "speak"],
    ["add-client", "--name", "kitchen", "--access-key", KEY],
]


def _config_path() -> Path:
    return Path(xdg_config_home()) / "hivemind-core" / "server.json"


def _write(content) -> Path:
    path = _config_path()
    if content is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return path


def _saved(path):
    return path.read_bytes() if path.exists() else None


@pytest.mark.parametrize("content", FILES.values(), ids=FILES.keys())
def test_commands_leave_server_json_as_it_is(content):
    path = _write(content)
    saved = _saved(path)
    runner = CliRunner()
    # `policy test` needs a client; `add-client` stores it in the database
    assert runner.invoke(hmcore_cmds, COMMANDS[-1]).exit_code == 0
    assert _saved(path) == saved

    for command in COMMANDS[:-1]:
        result = runner.invoke(hmcore_cmds, command)
        assert result.exit_code == 0, (command, result.output, result.exception)
        assert _saved(path) == saved, command


@pytest.mark.parametrize("command", [["print-config"], ["list-clients"]])
def test_a_read_only_server_json_can_be_read(command):
    path = _write('{"min_password_bits": 41}')
    path.chmod(0o444)

    result = CliRunner().invoke(hmcore_cmds, command)

    assert result.exit_code == 0, result.exception


def test_the_server_start_leaves_an_existing_file_as_it_is():
    path = _write(FILES["no network_protocol"])
    saved = path.read_bytes()

    config.init_server_config()

    assert path.read_bytes() == saved


def test_the_server_start_saves_the_defaults_when_there_is_no_file():
    path = _config_path()

    with mock.patch("hivemind_core.service.get_agent_protocol",
                    side_effect=RuntimeError("stop after the config step")):
        with pytest.raises(RuntimeError):
            HiveMindService.run(mock.MagicMock())

    saved = json.loads(path.read_text())
    assert "hivemind-websocket-plugin" in saved["network_protocol"]
    assert saved["database"]["module"] == "hivemind-sqlite-db-plugin"

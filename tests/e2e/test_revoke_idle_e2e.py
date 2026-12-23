"""An idle client is closed after a revoke, on a transport that reports no
keepalive. The mesh of the revoke tests has none."""
import math
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from hivemind_core.config import _DEFAULT
from hivemind_core.protocol import HiveMindListenerProtocol

from tests.e2e.test_revoke_e2e import (JSON, SQLITE, Database, _new_key,  # noqa: F401
                                       _revoke, mesh)

INTERVAL = 0.2
REVOKED = (1008, "invalid api key")


def _wait_for(condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


def _threads():
    return {t for t in threading.enumerate() if t.name == "hivemind-revoke-check"}


@pytest.fixture
def idle(mesh):  # noqa: F811
    def make(module=SQLITE):
        m = mesh(module)
        m.of_other_tests = _threads()
        m.protocol = m.master.hm_protocol
        m.protocol.revoke_check_interval = INTERVAL
        m.start()
        m.other_closed = []
        m.other._connection.disconnect = \
            lambda code=1000, reason="": m.other_closed.append((code, reason))
        return m
    return make


@pytest.mark.parametrize("module", [SQLITE, JSON])
def test_only_the_revoked_client_is_closed(idle, module):
    m = idle(module)
    assert len(_threads() - m.of_other_tests) == 1  # one for both clients
    time.sleep(3 * INTERVAL)
    assert m.closed == []

    # a message may use this row for 5 seconds, the check may not
    m.connection.resolve_user(m.protocol.db, force=True)
    _revoke(module, m.connection.key)

    assert _wait_for(lambda: m.closed, timeout=4)
    assert m.closed[0] == REVOKED
    assert m.other_closed == []
    assert [r["reason"] for r in m.protocol.get_recent_rejections()] == ["client_revoked"]


def test_a_client_whose_access_key_changed_is_closed(idle):
    m = idle()
    with Database(SQLITE) as db:
        row = db.get_client_by_api_key(m.connection.key)
        _new_key(row)
        db.update_item(row)

    assert _wait_for(lambda: m.closed)
    assert m.closed[0] == REVOKED
    assert m.other_closed == []


def test_a_change_that_leaves_the_key_closes_nobody(idle):
    m = idle()
    with Database(SQLITE) as db:
        row = db.get_client_by_api_key(m.connection.key)
        row.can_propagate = row.can_broadcast = row.is_admin = False
        row.allowed_types = []
        db.update_item(row)

    time.sleep(4 * INTERVAL)

    assert m.closed == m.other_closed == []


@pytest.mark.parametrize("fault", [
    {"return_value": None}, {"side_effect": OSError("database is locked")}])
def test_a_database_fault_closes_nobody_and_the_check_goes_on(idle, fault):
    m = idle()
    with patch.object(m.protocol.db, "refresh", **fault) as refresh:
        assert _wait_for(lambda: refresh.call_count >= 6)
    assert m.closed == m.other_closed == []

    _revoke(SQLITE, m.connection.key)

    assert _wait_for(lambda: m.closed)


def test_one_transport_that_can_not_close_hides_no_other_client(idle):
    m = idle()
    m.connection.disconnect = MagicMock(side_effect=OSError("no socket"))
    _revoke(SQLITE, m.connection.key)
    _revoke(SQLITE, m.other._connection.key)

    assert _wait_for(lambda: m.other_closed)
    assert _wait_for(lambda: m.connection.disconnect.call_count >= 3)  # later passes


def test_one_pass_closes_two_clients_that_leave_the_table_at_once(mesh):  # noqa: F811
    """HTTP and MQTT remove the client from the table inside the close."""
    m = mesh()
    protocol = m.master.hm_protocol
    protocol.revoke_check_interval = 0
    m.start()
    closed = []

    def leave(client):
        def disconnect(code=1000, reason=""):
            if client.peer in protocol.clients:  # it calls disconnect again
                closed.append((client, code, reason))
                protocol.handle_client_disconnected(client)
        return disconnect

    both = [m.connection, m.other._connection]
    assert list(protocol.clients.values()) == both
    for client in both:
        client.disconnect = leave(client)
        _revoke(SQLITE, client.key)

    protocol.close_revoked_clients()

    assert closed == [(client, *REVOKED) for client in both]
    assert protocol.clients == {}


def test_a_pass_that_fails_does_not_end_the_check(idle):
    m = idle()
    check = m.protocol.close_revoked_clients
    with patch.object(m.protocol, "close_revoked_clients",
                      side_effect=RuntimeError("no pass")) as failing:
        assert _wait_for(lambda: failing.call_count >= 2)
    assert m.protocol.close_revoked_clients == check

    _revoke(SQLITE, m.connection.key)

    assert _wait_for(lambda: m.closed)


def test_the_thread_ends_with_the_last_client_and_starts_with_the_next(idle):
    m = idle()
    clients = dict(m.protocol.clients)
    m.protocol.clients.clear()
    assert _wait_for(lambda: _threads() <= m.of_other_tests)

    m.protocol.clients.update(clients)
    m.protocol._revoke_check.start(INTERVAL)
    _revoke(SQLITE, m.connection.key)

    assert _wait_for(lambda: m.closed)


def test_a_shutdown_ends_the_thread_at_once(idle):
    m = idle()
    m.protocol.shutdown()
    m.protocol._revoke_check.start(3600)
    assert len(_threads() - m.of_other_tests) >= 1

    m.protocol.shutdown()

    assert _wait_for(lambda: _threads() <= m.of_other_tests, timeout=2)


@pytest.mark.parametrize("interval", [0, math.inf])
def test_an_interval_that_makes_no_check(mesh, interval):  # noqa: F811
    m = mesh()
    m.master.hm_protocol.revoke_check_interval = interval
    m.start()

    assert m.master.hm_protocol._revoke_check._stop is None


@pytest.mark.parametrize("config, interval", [
    ({}, 30), ({"revoke_check_interval": 5}, 5), ({"revoke_check_interval": 0}, 0),
    ({"revoke_check_interval": -1}, 30), ({"revoke_check_interval": "often"}, 30)])
def test_the_interval_comes_from_the_server_config(config, interval):
    assert _DEFAULT["revoke_check_interval"] == 30
    with patch("hivemind_core.protocol.get_server_config", return_value=config):
        protocol = HiveMindListenerProtocol(agent_protocol=MagicMock(), db=MagicMock())
    assert protocol.revoke_check_interval == interval

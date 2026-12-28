"""Regression tests for issue #118 — update_last_seen None deref.

``update_last_seen`` looked up the client row by api-key and immediately
dereferenced it (``user.last_seen = ...``). When the key has been revoked
or never existed, ``get_client_by_api_key`` returns ``None`` and the
method crashes with ``AttributeError``. It must guard for ``None`` and
no-op instead.
"""
import time
from unittest.mock import MagicMock

from hivemind_core.protocol import (HiveMindClientConnection,
                                    HiveMindListenerProtocol)


def _make_protocol(db):
    proto = object.__new__(HiveMindListenerProtocol)
    proto.db = db
    proto._last_seen_updates = {}
    proto.last_seen_update_interval = 0
    return proto


def _mock_db(returned_user):
    db = MagicMock()
    # support the `with self.db:` context manager used by update_last_seen
    db.__enter__.return_value = db
    db.__exit__.return_value = False
    db.get_client_by_api_key.return_value = returned_user
    db.refresh.return_value = returned_user
    return db


def _make_client(proto, key):
    return HiveMindClientConnection(
        key=key, send_msg=MagicMock(), disconnect=MagicMock(),
        handshake=MagicMock(), hm_protocol=proto,
        noise_transport=MagicMock())


def test_missing_key_does_not_crash():
    db = _mock_db(None)
    proto = _make_protocol(db)
    client = _make_client(proto, "revoked-key")

    # must not raise AttributeError
    proto.update_last_seen(client)

    db.get_client_by_api_key.assert_called_with("revoked-key")
    db.touch_client.assert_not_called()


def test_present_key_updates_last_seen():
    user = MagicMock(client_id=7, api_key="good-key")
    db = _mock_db(user)
    proto = _make_protocol(db)
    client = _make_client(proto, "good-key")

    proto.update_last_seen(client)

    db.touch_client.assert_called_once()
    client_id, key, last_seen = db.touch_client.call_args.args
    assert (client_id, key) == (7, "good-key")
    assert 0 <= time.time() - last_seen < 60

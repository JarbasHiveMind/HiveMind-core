# hivemind-core
# Copyright (C) 2026 Casimiro Ferreira
# SPDX-License-Identifier: Apache-2.0
import copy
from typing import Any, Callable, Dict, List, Optional, Iterable

from ovos_utils.log import LOG

from hivemind_core.config import get_server_config
from hivemind_plugin_manager import DatabaseFactory
from hivemind_plugin_manager.database import Client

#: how often an edit starts again because another process was first
EDIT_ATTEMPTS = 10


class ClientDatabase:

    def __init__(self, config=None):
        config = config or get_server_config()["database"]
        name = config["module"]
        db_class = DatabaseFactory.get_class(name)
        LOG.info(f"Database: {db_class.__name__}")
        self.db = db_class(**config.get(name, {}))

    def sync(self):
        """update db from disk if needed"""
        self.db.sync()

    def delete_client(self, key: str, client_id: Optional[int] = None) -> bool:
        """Revoke every row that holds ``key``: a lookup by key returns one
        row, and the key works as long as one row holds it. Returns False when
        no row holds it, or when the backend refused a write.

        Stops at the first write that fails. The row of ``client_id`` goes
        last: while it holds the key, the same call finds the other rows again.
        """
        # protocol.py imports this module
        from hivemind_core.protocol import REVOKED_API_KEY
        if key == REVOKED_API_KEY:
            return False  # not a key: each revoked row has this text
        rows = [client for client in self.db if client.api_key == key]
        rows.sort(key=lambda client: client.client_id == client_id)
        return bool(rows) and all(self.db.delete_item(row) for row in rows)

    def get_clients_by_name(self, name: str) -> List[Client]:
        return self.db.search_by_value("name", name)

    def get_client_by_api_key(self, api_key: str) -> Optional[Client]:
        return self.db.get_client_by_api_key(api_key)

    def get_client_by_id(self, client_id: int) -> Optional[Client]:
        return self.db.get_client_by_id(client_id)

    def refresh(self, client_id: int) -> Optional[Client]:
        return self.db.refresh(client_id)

    def add_client(self,
                   name: str,
                   key: str = "",
                   admin: bool = False,
                   allowed_types: Optional[List[str]] = None,
                   password: Optional[str] = None,
                   metadata: Optional[Dict[str, Any]] = None,
                   # Deprecated kwargs — folded into metadata. Kept so the
                   # CLI and external callers using the old signature keep
                   # working. Client.deserialize handles the same migration
                   # on the read side.
                   intent_blacklist: Optional[List[str]] = None,
                   skill_blacklist: Optional[List[str]] = None,
                   message_blacklist: Optional[List[str]] = None) -> bool:
        meta = dict(metadata) if metadata else {}
        for k, v in (("skill_blacklist", skill_blacklist),
                     ("intent_blacklist", intent_blacklist),
                     ("message_blacklist", message_blacklist)):
            if v:
                meta.setdefault(k, list(v))

        def update(user: Client) -> None:
            if name:
                user.name = name
            if allowed_types:
                user.allowed_types = allowed_types
            # unlike the fields above, admin is compared against None so that
            # an explicit admin=False demotes the client instead of being
            # read as "no change"
            if admin is not None:
                user.is_admin = admin
            if password:
                user.password = password
            if meta:
                # merge — don't blow away existing metadata
                merged = dict(user.metadata)
                merged.update(meta)
                user.metadata = merged

        # protocol.py imports this module
        from hivemind_core.protocol import REVOKED_API_KEY
        try:
            if key == REVOKED_API_KEY:
                raise ValueError(f"'{key}' is not an access key, "
                                 f"it marks a revoked client")
            user = self.get_client_by_api_key(key)
            if user:
                return self.edit_client(user.client_id, update, key) is not None
            self.db.insert_item(Client(
                api_key=key,
                name=name,
                client_id=0,  # the backend gives the id
                is_admin=admin,
                password=password,
                allowed_types=allowed_types or [],
                metadata=meta,
            ))
            return True
        except Exception as e:
            LOG.error(f"the database did not add the client: {e}")
            return False

    def edit_client(self, client_id: int, change: Callable[[Client], None],
                    api_key: Optional[str] = None) -> Optional[Client]:
        """Change one client without losing a change of another process.

        ``change`` gets a copy of the row and edits it. It runs again with the
        new row when another process was first, so it must have no other
        effect. The result is saved when this method returns. ``last_seen``
        is not written, see :meth:`touch_client`.

        Returns the client as saved, or None when there is no such row or when
        it does not hold ``api_key``. Raises when the backend can not save it.
        """
        for _ in range(EDIT_ATTEMPTS):
            old = self.db.get_client_by_id(client_id)
            if old is None or api_key not in (None, old.api_key):
                return None
            new = copy.deepcopy(old)
            change(new)
            new.last_seen = old.last_seen
            if new.same_row(old) or self.db.replace_item_if_unchanged(old, new):
                return new
        raise RuntimeError(f"client {client_id} was changed by another process "
                           f"{EDIT_ATTEMPTS} times during one edit")

    def touch_client(self, client_id: int, api_key: str, last_seen: float) -> bool:
        """Save ``last_seen`` and no other field. Returns False when the row
        does not hold ``api_key``."""
        return self.db.touch_item(client_id, api_key, last_seen)

    def update_item(self, client: Client) -> bool:
        """Returns False, and logs an error, when the backend refused it."""
        written = self.db.update_item(client)
        if not written:
            LOG.error(f"the database did not update client {client.client_id}")
        return written

    def commit(self) -> bool:
        """Save the changes. Returns False, and logs an error, when the
        backend could not."""
        try:
            saved = self.db.commit()
        except Exception as e:
            LOG.error(f"the database did not save its changes: {e}")
            return False
        if not saved:
            LOG.error("the database did not save its changes")
        return saved

    def total_clients(self) -> int:
        return len(self.db)

    def __enter__(self):
        """Context handler"""
        return self

    def __iter__(self) -> Iterable[Client]:
        yield from self.db

    def __exit__(self, _type, value, traceback):
        """Commits changes and Closes the session"""
        self.commit()

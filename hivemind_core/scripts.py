# hivemind-core
# Copyright (C) 2026 Casimiro Ferreira
# SPDX-License-Identifier: Apache-2.0
import ipaddress
import os
import socket
from dataclasses import fields
from typing import Callable, Optional

import click
import json
from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table

from hivemind_plugin_manager.database import Client

from hivemind_core.database import ClientDatabase
from hivemind_core.service import HiveMindService
from hivemind_core.config import edit_server_config, get_server_config
from hivemind_core.protocol import REVOKED_API_KEY


def parse_client_metadata(metadata):
    """Parse client metadata from a JSON object string."""
    if metadata is None:
        return None
    try:
        parsed = json.loads(metadata)
    except json.JSONDecodeError as e:
        raise click.BadParameter("must be valid JSON") from e
    if not isinstance(parsed, dict):
        raise click.BadParameter("must be a JSON object")
    return parsed


def prompt_node_id(db: ClientDatabase) -> str:
    """Ask the operator to pick a client id, listing the known clients.

    Exits the process when there is nothing to pick from, or when the
    operator selects the synthetic "Exit" choice.
    """
    table = Table(title="HiveMind Clients")
    table.add_column("ID", justify="right", style="cyan", no_wrap=True)
    table.add_column("Name", style="magenta")
    table.add_column("Allowed Msg Types", style="yellow")
    _choices = []
    for client in db:
        if client.client_id != -1:
            table.add_row(
                str(client.client_id),
                client.name,
                str(client.allowed_types),
            )
            _choices.append(str(client.client_id))

    if not _choices:
        print("No clients found!")
        exit()
    elif len(_choices) > 1:
        console = Console()
        console.print(table)
        _exit = str(max(int(i) for i in _choices) + 1)
        node_id = Prompt.ask(
            f"Which client do you want to select? ({_exit} = 'Exit')",
            choices=_choices + [_exit],
        )
        if node_id == _exit:
            console.print("User exit", style="red")
            exit()
    else:
        node_id = _choices[0]
    return node_id


def resolve_client(db: ClientDatabase, node_id) -> Optional[Client]:
    """Look up the client for ``node_id``, prompting when it was omitted.

    Returns None when no client carries that id — every caller reports
    that to the operator itself.
    """
    if node_id is None:
        node_id = prompt_node_id(db)
    # An access key is accepted as well as a numeric id: error messages the
    # node logs identify a client by its access key, and an operator following
    # such a message verbatim would otherwise get "not a valid integer".
    wanted = str(node_id)
    for client in db:
        if client.api_key == wanted:
            return client
    try:
        numeric = int(wanted)
    except (TypeError, ValueError):
        return None
    for client in db:
        if client.client_id == numeric:
            return client
    return None


def save(db: ClientDatabase, written: bool) -> None:
    """Commit, and end the command with an error when the change did not
    reach the storage. ``written`` is the result of the write itself.

    Call it before the command reports success.
    """
    if not written or not db.commit():
        raise click.ClickException(
            "the database did not save the change. Check that this user can "
            "write to the database and that the disk is not full.")


def edit(db: ClientDatabase, client: Client,
         change: Callable[[Client], None]) -> Client:
    """Save ``change`` of ``client``, and return the client as saved. End the
    command with an error when it was not saved.

    ``change`` can run more than once, see ``ClientDatabase.edit_client``.
    """
    try:
        saved = db.edit_client(client.client_id, change, client.api_key)
    except Exception as e:
        raise click.ClickException(
            f"the database did not save the change: {e}. Check that this user "
            f"can write to the database and that the disk is not full.") from e
    if saved is None:
        raise click.ClickException(
            f"client {client.client_id} no longer has its access key in the "
            f"database. Another process revoked or changed it, or the read "
            f"failed. Nothing was changed.")
    return saved


@click.group(help="HiveMind-core admin CLI.")
def hmcore_cmds():
    pass


@hmcore_cmds.command(help="Print HiveMind server configuration.")
def print_config():
    cfg = json.dumps(get_server_config(), indent=2, ensure_ascii=False)
    Console().print(cfg)


@hmcore_cmds.command(help="Start listening for HiveMind connections.", name="listen")
def listen():
    HiveMindService().run()


@hmcore_cmds.command(
    help="Save the local bind address for enabled HTTP and WebSocket listeners. "
         "Restart hivemind-core to apply it.",
    name="set-bind-host",
)
@click.argument("host")
@click.option("--force", is_flag=True,
              help="Skip the local bind check for an address available only later or in another network namespace.")
def set_bind_host(host, force):
    """Change listener addresses without changing ports or enabling transports."""
    try:
        address = ipaddress.ip_address(host)
        # listeners open IPv6 sockets with IPV6_V6ONLY, which cannot bind ::ffff:a.b.c.d
        if address.version == 6 and address.ipv4_mapped:
            address = address.ipv4_mapped
        host = str(address)
    except ValueError as e:
        raise click.BadParameter(
            "use a local IPv4 or IPv6 address, such as 10.2.0.1 or ::1; "
            "subnets, URLs, and port numbers are not bind addresses",
            param_hint="HOST",
        ) from e

    if not force:
        family = socket.AF_INET if address.version == 4 else socket.AF_INET6
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                endpoint = (host, 0)
                if getattr(address, "scope_id", None):
                    # a (host, port) pair drops the zone of fe80::1%eth0
                    endpoint = socket.getaddrinfo(
                        host, 0, family, socket.SOCK_STREAM, 0,
                        socket.AI_NUMERICHOST)[0][4]
                probe.bind(endpoint)
        except OSError as e:
            raise click.ClickException(
                f"Cannot bind to {host} in this network namespace: {e}. "
                "Choose an available local address, or use --force to configure "
                "an address for later use. No configuration was saved.") from e

    with edit_server_config() as cfg:
        protocols = cfg.get("network_protocol")
        if not isinstance(protocols, dict):
            raise click.ClickException(
                "network_protocol must be a JSON object; "
                "fix server.json before changing its bind address.")
        listeners = [name for name in ("hivemind-websocket-plugin",
                                       "hivemind-http-plugin")
                     if name in protocols]
        if not listeners:
            raise click.ClickException(
                "No HTTP or WebSocket listener is enabled in network_protocol. "
                "Enable a transport in server.json first.")
        for name in listeners:
            if not isinstance(protocols[name], dict):
                raise click.ClickException(
                    f"network_protocol.{name} must be a JSON object; "
                    "fix server.json before changing its bind address.")

        cfg["network_protocol"] = {
            name: {**settings, "host": host} if name in listeners else settings
            for name, settings in protocols.items()
        }
    click.echo(f"Saved bind address {host} for {', '.join(listeners)} "
               f"in {cfg.path}. Restart hivemind-core to apply it.")


@hmcore_cmds.command(
    help="Derive the 32-byte v3 Noise PSK for provisioning a constrained client "
         "(microcontroller) that cannot run argon2id on-device.",
    name="derive-psk",
)
@click.option("--password", required=True, type=str, help="The shared site password.")
@click.option("--node-id", required=True, type=str,
              help="This server's node id (the PSK is salted with SHA-256(node_id), "
                   "so the PSK is server-specific).")
def derive_psk(password, node_id):
    """Print the hex-encoded 32-byte Noise PSK to flash onto a constrained device.

    Equals ``argon2id(password, SHA-256(node_id))`` — identical to what a capable
    peer derives at connect time (HIVEMIND-CRYPTO-1 §3.4), so the two
    interoperate with no server-side distinction.
    """
    from poorman_handshake.noise import derive_psk as _derive
    print(_derive(password, node_id=node_id).hex())


@hmcore_cmds.command(help="Add credentials for a new client.", name="add-client")
@click.option("--name", required=False, type=str)
@click.option("--access-key", required=False, type=str)
@click.option("--password", required=False, type=str)
@click.option("--admin", default=False, required=False, type=bool)
@click.option("--metadata", required=False, type=str, help="Client metadata as a JSON object.")
@click.option("--allow-weak-password", is_flag=True, default=False,
              help="Skip the password-strength check (not recommended). By default a "
                   "guessable/low-entropy --password is refused.")
@click.option("--allow", "allow_types", multiple=True, required=False, type=str,
              metavar="<type>",
              help="Message type the new client MAY send upward. Repeatable. "
                   "Without it the client starts with an empty whitelist and is "
                   "denied on every message until types are granted.")
def add_client(name, access_key, password, admin, metadata, allow_weak_password,
               allow_types):
    """Add a client, generating any credential the operator did not supply.

    The access key admits the client; the password derives the v3 Noise PSK
    (HIVEMIND-CRYPTO-1 §3.4). Those are the only two credentials — the Noise
    handshake is the sole key exchange, so there is no pre-shared crypto key.

    A new client, admin or not, starts with an empty allowed_types whitelist
    (deny-by-default, HIVEMIND-POLICY-1 §4) unless --allow names the types it
    may send. --allow grants exactly the types given, and nothing else.
    """
    if any(not t.strip() for t in allow_types):
        raise click.BadParameter("a message type cannot be empty", param_hint="--allow")
    if any(t != "".join(t.split()) for t in allow_types):
        raise click.BadParameter("a message type cannot contain white space", param_hint="--allow")
    if access_key == REVOKED_API_KEY:
        raise click.ClickException(
            f"'{REVOKED_API_KEY}' is not an access key, it marks a revoked client.")
    # Ban low-entropy, guessable passwords at ingestion time. Only a
    # user-supplied password is checked — an auto-generated one is always
    # high-entropy. The runtime handshake re-checks as a backstop (see
    # protocol/config); this is the primary gate.
    if password and not allow_weak_password:
        from poorman_handshake import check_password_strength, WeakPasswordError
        min_bits = get_server_config()["min_password_bits"]
        try:
            check_password_strength(password, min_bits=min_bits)
        except WeakPasswordError as e:
            raise click.BadParameter(
                f"{e}\nPass --allow-weak-password to override.", param_hint="--password"
            )

    requested_access_key = access_key
    password = password or os.urandom(16).hex()
    access_key = access_key or os.urandom(16).hex()
    client_metadata = parse_client_metadata(metadata)

    with ClientDatabase() as db:
        if requested_access_key:
            existing = db.get_client_by_api_key(requested_access_key)
            if existing is not None:
                raise click.ClickException(
                    f"A client already exists for access key '{requested_access_key}' "
                    f"(Node ID: {existing.client_id}, Friendly Name: {existing.name}).\n"
                    "add-client would overwrite its admin status and password. "
                    "Use rename-client / allow-* / blacklist-* / delete-client to "
                    "modify the existing client instead."
                )
        name = name or f"HiveMind-Node-{db.total_clients()}"
        print(f"Database backend: {db.db.__class__.__name__}")
        # exactly the types the operator passed, each once; none means an
        # empty whitelist. A repeat would survive one blacklist-msg.
        granted = list(dict.fromkeys(allow_types))
        success = db.add_client(name, access_key, password=password,
                                admin=admin, metadata=client_metadata,
                                allowed_types=granted)
        save(db, success)

        # verify
        user = db.get_client_by_api_key(access_key)
        if user is None:
            raise ValueError(f"User not found: {name}")

        print("Credentials added to database!\n")
        print("Node ID:", user.client_id)
        print("Admin Privileges:", admin)
        print("Friendly Name:", name)
        print("Access Key:", access_key)
        print("Password:", password)
        if client_metadata is not None:
            print("Metadata:", json.dumps(user.metadata, sort_keys=True, ensure_ascii=False))

        print("Allowed Message Types:", ", ".join(user.allowed_types) or "(none — the client is DENIED on every message)")
        if not user.allowed_types:
            print(
                "\nNOTE: Allowed message types is empty — this client will be DENIED on every message.\n"
                "      Grant access explicitly, e.g.:\n"
                f"      hivemind-core allow-msg ovos.utterance.handle recognizer_loop:utterance {user.client_id}\n"
                "      (a client is admitted on the exact topic it sends: ovos.utterance.handle is\n"
                "      the current name, recognizer_loop:utterance the legacy one)\n"
                "      (admin status does not exempt a client from the message type whitelist)"
            )


@hmcore_cmds.command(help="Rename a client in the database.", name="rename-client")
@click.argument("node_id", required=False, type=str)
@click.option("--name", required=True, type=str, help="The new friendly name for the client")
def rename_client(node_id, name):
    """Rename a client.

    ``--name`` is required. It used to be optional and was assigned
    unconditionally, so omitting it blanked the client's name and printed
    "Renamed 'kitchen' to None" — a destructive edit reported as a success,
    with no way to recover the old name.

    ``node_id`` is a string for the same reason as in ``reset-noise-pin``:
    the node names clients by access key in its logs, and coercing to int
    rejected the value an operator would copy from there before
    ``resolve_client`` ever saw it.
    """
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        old_name = client.name
        edit(db, client, lambda c: setattr(c, "name", name))
        print(f"Renamed '{old_name}' to '{name}'")


@hmcore_cmds.command(
    help="Forget a client's pinned Noise static key so it can pair again.",
    name="reset-noise-pin")
# str, not int: the node logs this command with the client's ACCESS KEY, and
# click would reject that with "is not a valid integer" before resolve_client
# ever saw it — leaving the operator exactly as stuck as before.
@click.argument("node_id", required=False, type=str)
def reset_noise_pin(node_id):
    """Clear the TOFU-pinned Noise static key for one client.

    The pin is what stops an unknown key answering for a known client
    (CRYPTO-1 §3.5), so the node refuses any protocol v3 handshake whose
    static key contradicts it. A client that legitimately lost its key —
    reinstalled, reflashed, moved to new hardware, or rebuilt its identity
    file — therefore cannot reconnect at all, and before this command the
    only way out was editing the database by hand.

    Clearing the pin re-arms trust-on-first-use: the next handshake pins
    whatever key that client presents. Only run it when the client really did
    change, since it is exactly the check that would otherwise catch an
    impostor.
    """
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if not (client.metadata or {}).get("noise_pubkey"):
            print(f"{client.name} has no pinned Noise key — nothing to reset")
            return
        edit(db, client, lambda c: c.metadata.pop("noise_pubkey", None))
        print(f"Forgot the pinned Noise key for {client.name}. "
              "Its next connection will pin the key it presents.")


@hmcore_cmds.command(help="Give administrator powers to a client in the database.", name="make-admin")
@click.argument("node_id", required=False, type=str)
def make_admin(node_id):
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if client.is_admin:
            print(f"{client.name} is already an administrator!")
            return
        edit(db, client, lambda c: setattr(c, "is_admin", True))
        print(f"Gave administrator powers to {client.name}")


@hmcore_cmds.command(help="Revoke administrator powers from a client in the database.", name="revoke-admin")
@click.argument("node_id", required=False, type=str)
def revoke_admin(node_id):
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if not client.is_admin:
            print(f"{client.name} is not an administrator")
            return
        edit(db, client, lambda c: setattr(c, "is_admin", False))
        print(f"Revoked administrator powers for {client.name}")


@hmcore_cmds.command(help="Remove credentials for a client.", name="delete-client")
@click.argument("node_id", required=False, type=str)
@click.option("--yes", is_flag=True, default=False,
              help="Skip the confirmation prompt (for scripting).")
def delete_client(node_id, yes):
    """Delete a client, permanently revoking its credentials.

    Destructive, so it always confirms before deleting — including when
    ``node_id`` is omitted and there is exactly one client: without this,
    a bare ``delete-client`` would silently auto-select and remove the
    only client on the server. ``--yes`` skips the prompt for scripting.
    """
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if client.api_key == REVOKED_API_KEY:
            print(f"Client {client.client_id} is already revoked.")
            return
        if not yes and not click.confirm(
                f"Delete client '{client.name}' (id {client.client_id})? "
                "This permanently revokes its credentials."):
            print("Aborted.")
            return
        others = [c.client_id for c in db if c.api_key == client.api_key
                  and c.client_id != client.client_id]
        save(db, db.delete_client(client.api_key, client.client_id))
        print("Revoked credentials!\n")
        print("Node ID:", client.client_id)
        if others:
            print("Also revoked, with the same access key:", others)
        print("Friendly Name:", client.name)
        print("Access Key:", client.api_key)
        print("Password:", client.password)


@hmcore_cmds.command(help="List all clients and their credentials.", name="list-clients")
def list_clients():
    console = Console()
    table = Table(title="HiveMind Credentials:")
    table.add_column("ID", justify="center")
    table.add_column("Name", justify="center")
    table.add_column("Access Key", justify="center")
    table.add_column("Password", justify="center")

    with ClientDatabase() as db:
        for x in db:
            if x["client_id"] != -1:
                table.add_row(
                    str(x["client_id"]),
                    x["name"],
                    x["api_key"],
                    x["password"],
                )

    console.print(table)


@hmcore_cmds.command(help="Export clients and credentials to a CSV file.", name="export-clients")
@click.option("--path", required=False, type=str)
def export_clients(path):
    """Write the CSV to --path (a directory gets 'hivemind_clients.csv'),
    or to stdout when no path is given."""
    if path and os.path.isdir(path):
        path = os.path.join(path, "hivemind_clients.csv")

    CSV = "client_id,name,is_admin,access_key,password"
    with ClientDatabase() as db:
        for x in db:
            if x["client_id"] != -1:
                CSV += f"\n{x['client_id']},{x['name']},{x['is_admin']},{x['api_key']},{x['password']}"
    if path:
        with open(path, "w") as f:
            f.write(CSV)
    else:
        print(CSV)


@hmcore_cmds.command(help="Allow message types to be sent from a client.", name="allow-msg")
@click.argument("args", required=True, type=str, nargs=-1)
def allow_msg(args):
    """Grant message types to a client. Accepts several types in one call.

    ``allow-msg <type> [node_id]`` grants one type; with no node_id it
    prompts for the client, as before. ``allow-msg <type> <type>... <node_id>``
    grants several: with two or more arguments the last one MUST be a known
    client id or access key. If it is not, nothing is granted. This command
    writes permissions, so a mistyped target fails closed instead of falling
    back to the prompt, which on a one-client server picks that client without
    asking and would store the typo as a message type.
    """
    types = list(args)
    if any(not t.strip() for t in types):
        print("A message type cannot be empty; nothing was granted.")
        return
    if any(t != "".join(t.split()) for t in types):
        print("A message type cannot contain white space; nothing was granted.")
        return
    with ClientDatabase() as db:
        if len(types) == 1:
            client = resolve_client(db, None)
        else:
            client = resolve_client(db, types.pop())
        if client is None:
            print("Invalid Node ID!")
            return
        # each type once: a repeat in one call would store two copies, and
        # one blacklist-msg would then leave the type granted
        new = [t for t in dict.fromkeys(types) if t not in client.allowed_types]

        def grant(c: Client) -> None:
            c.allowed_types += [t for t in new if t not in c.allowed_types]

        edit(db, client, grant)
        name = client.name
        for t in new:
            print(f"Allowed '{t}' for {name}")
        for t in dict.fromkeys(types):
            if t not in new:
                print(f"Client {name} already allowed '{t}'")


@hmcore_cmds.command(help="Blacklist a message type from a client.", name="blacklist-msg")
@click.argument("msg_type", required=True, type=str)
@click.argument("node_id", required=False, type=str)
def blacklist_msg(msg_type, node_id):
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if msg_type not in client.allowed_types:
            print(f"Client '{client.name}' message already blacklisted: '{msg_type}'")
            return
        # remove every copy: a row written before repeats were refused can
        # hold the type twice (HIVEMIND-POLICY-1 §4, a revocation takes effect)
        edit(db, client, lambda c: setattr(
            c, "allowed_types", [t for t in c.allowed_types if t != msg_type]))
        print(f"Blacklisted '{msg_type}' for {client.name}")


# HiveMessage type an operator can toggle -> the Client field holding it
CAPABILITY_FIELDS = {
    "ESCALATE": "can_escalate",
    "PROPAGATE": "can_propagate",
}


def toggle_capability(label: str, node_id, allow: bool) -> None:
    """Grant or revoke one of the routing capabilities in CAPABILITY_FIELDS."""
    attr = CAPABILITY_FIELDS[label]
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if allow:
            if getattr(client, attr):
                print(f"Client {client.name} already allowed to send '{label}' messages")
                exit()
            edit(db, client, lambda c: setattr(c, attr, True))
            print(f"Allowed '{label}' messages for {client.name}")
        else:
            if not getattr(client, attr):
                print(f"Client '{client.name}' '{label}' messages already blacklisted")
                return
            edit(db, client, lambda c: setattr(c, attr, False))
            print(f"Blacklisted '{label}' messages for {client.name}")


@hmcore_cmds.command(help="allow 'BROADCAST' messages to be sent from a client", name="allow-broadcast")
@click.argument("node_id", required=False, type=str)
def allow_broadcast(node_id):
    """Grant a client permission to send 'BROADCAST' messages.

    The client must also be an admin — broadcast is an admin privilege and
    this grant only narrows it.
    """
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if client.can_broadcast:
            print(f"Client {client.name} already allowed to send 'BROADCAST' messages")
            exit()
        edit(db, client, lambda c: setattr(c, "can_broadcast", True))
        print(f"Allowed 'BROADCAST' messages for {client.name}")
        if not client.is_admin:
            print(f"NOTE: {client.name} is not an admin, so it still can not broadcast")


@hmcore_cmds.command(help="blacklist 'BROADCAST' messages from being sent by a client", name="blacklist-broadcast")
@click.argument("node_id", required=False, type=str)
def blacklist_broadcast(node_id):
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        if client.can_broadcast:
            edit(db, client, lambda c: setattr(c, "can_broadcast", False))
            print(f"Blacklisted 'BROADCAST' messages for {client.name}")
            return
        print(f"Client '{client.name}' 'BROADCAST' messages already blacklisted")


@hmcore_cmds.command(help="Allow 'ESCALATE' messages to be sent from a client.", name="allow-escalate")
@click.argument("node_id", required=False, type=str)
def allow_escalate(node_id):
    toggle_capability("ESCALATE", node_id, allow=True)


@hmcore_cmds.command(help="blacklist 'ESCALATE' messages from being sent by a client", name="blacklist-escalate")
@click.argument("node_id", required=False, type=str)
def blacklist_escalate(node_id):
    toggle_capability("ESCALATE", node_id, allow=False)


@hmcore_cmds.command(help="allow 'PROPAGATE' messages to be sent from a client", name="allow-propagate")
@click.argument("node_id", required=False, type=str)
def allow_propagate(node_id):
    toggle_capability("PROPAGATE", node_id, allow=True)


@hmcore_cmds.command(help="blacklist 'PROPAGATE' messages from being sent by a client", name="blacklist-propagate")
@click.argument("node_id", required=False, type=str)
def blacklist_propagate(node_id):
    toggle_capability("PROPAGATE", node_id, allow=False)


##########################
# skill / intent permissions — OVOS-policy-specific. These manage the
# ``skill_blacklist`` / ``intent_blacklist`` lists in ``Client.metadata``,
# which OVOSAgentPolicy (hivemind-ovos-agent-plugin) injects into the OVOS
# session when it is configured in the server's ``policy.chain``. They have
# no effect unless that policy is active. ``set-metadata`` below writes
# arbitrary metadata keys for any other policy that reads them.


def _toggle_metadata_blacklist(metadata_key: str, value: str,
                               node_id: int, add: bool) -> None:
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return
        present = value in (client.metadata.get(metadata_key) or [])
        if add and present:
            print(f"Client {client.name} already has '{value}' "
                  f"in {metadata_key}")
            return
        if not add and not present:
            print(f"'{value}' is not in {metadata_key} for "
                  f"client {client.name}")
            return

        def change(c: Client) -> None:
            others = [v for v in c.metadata.get(metadata_key) or [] if v != value]
            c.metadata[metadata_key] = others + [value] if add else others

        edit(db, client, change)
        verb = "Blacklisted" if add else "Unblacklisted"
        print(f"{verb} '{value}' for {client.name}")


@hmcore_cmds.command(help="Blacklist a skill for a client. OVOS-policy: requires "
                          "OVOSAgentPolicy in the server's policy.chain.",
                     name="blacklist-skill")
@click.argument("skill_id", required=True, type=str)
@click.argument("node_id", required=False, type=str)
def blacklist_skill(skill_id, node_id):
    _toggle_metadata_blacklist("skill_blacklist", skill_id, node_id, add=True)


@hmcore_cmds.command(help="Remove a skill from a client's blacklist. OVOS-policy: "
                          "requires OVOSAgentPolicy in the server's policy.chain.",
                     name="allow-skill")
@click.argument("skill_id", required=True, type=str)
@click.argument("node_id", required=False, type=str)
def unblacklist_skill(skill_id, node_id):
    _toggle_metadata_blacklist("skill_blacklist", skill_id, node_id, add=False)


@hmcore_cmds.command(help="Blacklist an intent for a client. OVOS-policy: requires "
                          "OVOSAgentPolicy in the server's policy.chain.",
                     name="blacklist-intent")
@click.argument("intent_id", required=True, type=str)
@click.argument("node_id", required=False, type=str)
def blacklist_intent(intent_id, node_id):
    _toggle_metadata_blacklist("intent_blacklist", intent_id, node_id, add=True)


@hmcore_cmds.command(help="Remove an intent from a client's blacklist. OVOS-policy: "
                          "requires OVOSAgentPolicy in the server's policy.chain.",
                     name="allow-intent")
@click.argument("intent_id", required=True, type=str)
@click.argument("node_id", required=False, type=str)
def unblacklist_intent(intent_id, node_id):
    _toggle_metadata_blacklist("intent_blacklist", intent_id, node_id, add=False)


@hmcore_cmds.command(
    help="Set arbitrary metadata on a client. Metadata keys are consumed by "
         "policy plugins — OVOSAgentPolicy reads 'skill_blacklist'/'intent_blacklist'; "
         "other policies may read their own keys. Merge a JSON object with --metadata "
         "and/or set one entry with --key/--value; --unset removes a key.",
    name="set-metadata")
@click.argument("node_id", required=False, type=str)
@click.option("--metadata", required=False, type=str,
              help="JSON object merged into the client's metadata.")
@click.option("--key", required=False, type=str,
              help="A single metadata key to set (use with --value).")
@click.option("--value", required=False, type=str,
              help="Value for --key; parsed as JSON when possible, else stored as a string.")
@click.option("--unset", required=False, type=str, help="Remove a metadata key.")
def set_metadata(node_id, metadata, key, value, unset):
    """Merge admin-defined metadata into an existing client's record."""
    updates = parse_client_metadata(metadata) or {}
    if key is not None:
        if value is None:
            raise click.BadParameter("--key requires --value")
        try:
            updates[key] = json.loads(value)
        except (ValueError, TypeError):
            updates[key] = value
    if not updates and unset is None:
        raise click.BadParameter("pass --metadata, --key/--value, or --unset")
    with ClientDatabase() as db:
        client = resolve_client(db, node_id)
        if client is None:
            print("Invalid Node ID!")
            return

        def change(c: Client) -> None:
            c.metadata.update(updates)
            c.metadata.pop(unset, None)

        client = edit(db, client, change)
        print(f"Updated metadata for {client.name}:",
              json.dumps(client.metadata, sort_keys=True, ensure_ascii=False))


@hmcore_cmds.command(
    help="Copy all clients from one database backend to another (e.g. JSON "
         "to SQLite). Records are copied with their full credentials and "
         "metadata; the source is left untouched.",
    name="migrate-db")
@click.option("--from", "from_module", default="hivemind-json-db-plugin",
              show_default=True, help="Source database backend module.")
@click.option("--to", "to_module", default="hivemind-sqlite-db-plugin",
              show_default=True, help="Target database backend module.")
@click.option("--replace", is_flag=True,
              help="Let the source win: replace the clients of the target that "
                   "differ from the source.")
def migrate_db(from_module, to_module, replace):
    """Migrate the client store between backends, preserving each record's
    api_key, password hash, allowed_types, and metadata.

    A client that the target already holds keeps the values of the target,
    unless --replace is given: a permission or a password can have changed
    there since an earlier run."""
    if from_module == to_module:
        click.echo("--from and --to are the same backend; nothing to do.", err=True)
        raise click.Abort()
    cfg = {"name": "clients", "subfolder": "hivemind-core"}
    src = ClientDatabase(config={"module": from_module, from_module: cfg})
    dst = ClientDatabase(config={"module": to_module, to_module: cfg})
    clients = list(src)
    held = {c.client_id: c for c in dst}

    id_of_key = {}
    for client in clients:
        first = id_of_key.setdefault(client.api_key, client.client_id)
        if first != client.client_id and client.api_key != REVOKED_API_KEY:
            raise click.ClickException(
                f"{from_module} holds the same access key under the ids "
                f"{first} and {client.client_id}. Nothing was migrated. Remove "
                f"both with delete-client, then add the client again with "
                f"add-client --access-key.")
    id_of_key.pop(REVOKED_API_KEY, None)

    other_key = [c.client_id for c in clients if c.client_id in held
                 and held[c.client_id].api_key != c.api_key]
    other_id = [i for i, c in held.items() if id_of_key.get(c.api_key, i) != i]
    if (other_key or other_id) and not replace:
        reasons = []
        if other_key:
            reasons.append(f"{to_module} already holds another access key "
                           f"under each of these ids: {other_key}.")
        if other_id:
            reasons.append(f"{to_module} already holds an access key of "
                           f"{from_module} under each of these other ids: "
                           f"{other_id}.")
        raise click.ClickException(
            f"{' '.join(reasons)} Nothing was migrated. To replace these "
            f"clients, repeat the command with --replace.")

    # client id -> names of the fields that differ, for one and the same client
    changed = {}
    for client in clients:
        mine = held.get(client.client_id)
        if mine is None or client.client_id in other_key:
            continue
        names = [f.name for f in fields(Client)
                 if getattr(mine, f.name) != getattr(client, f.name)]
        if names:
            changed[client.client_id] = names

    for client_id in other_id:
        if not dst.db.delete_item(held[client_id]):
            raise click.ClickException(
                f"{to_module} did not revoke client {client_id}; "
                f"the migration is not complete.")
    written = [c for c in clients
               if replace or c.client_id not in held]
    for client in written:
        if not dst.db.add_item(client):
            raise click.ClickException(
                f"{to_module} refused client {client.client_id}; "
                f"the migration is not complete.")
    if not dst.db.commit():
        raise click.ClickException(
            f"{to_module} could not save the clients; nothing was migrated.")
    # a new instance reads what was stored, not what this process holds
    stored = ClientDatabase(config={"module": to_module, to_module: cfg})
    missing = [c.client_id for c in clients
               if getattr(stored.get_client_by_id(c.client_id), "api_key", None)
               != c.api_key]
    if missing:
        raise click.ClickException(
            f"{to_module} does not hold {len(missing)} of {len(clients)} "
            f"client(s) after the write: {missing}")
    print(f"Migrated {len(written)} client(s) from {from_module} to {to_module}.")
    if other_key:
        print(f"Replaced the client(s) of {to_module} with these ids: {other_key}")
    revoked = [i for i in other_id if i not in id_of_key.values()]
    if revoked:
        print(f"Revoked these ids of {to_module}, their access key has another "
              f"id in {from_module}: {revoked}")
    for client_id, names in changed.items():
        if replace:
            print(f"Replaced in client {client_id}: {', '.join(names)}")
        else:
            print(f"Client {client_id} keeps the values of {to_module} for: "
                  f"{', '.join(names)}. To replace them, use --replace.")


@hmcore_cmds.group(name="policy", help="Inspect the policy admission chain.")
def policy_group():
    pass


@policy_group.command(name="list", help="Print the loaded policy chain.")
def policy_list():
    """List the built-in policies (always first, non-removable) followed
    by every plugin built from ``policy.chain`` in server config."""
    from hivemind_core.policy import (DefaultSessionPolicy,
                                      MessageTypeACLPolicy, PolicyChain)
    cfg = get_server_config()
    builtins = [MessageTypeACLPolicy(), DefaultSessionPolicy()]
    try:
        chain = PolicyChain.from_config(cfg)
    except Exception as e:
        click.echo(f"failed to build chain from config: {e}", err=True)
        chain = PolicyChain()
    table = Table(title="Policy Chain")
    table.add_column("Position", justify="right", style="cyan")
    table.add_column("Plugin", style="magenta")
    table.add_column("Source", style="yellow")
    for i, plug in enumerate(builtins):
        table.add_row(str(i), type(plug).__name__, "builtin")
    for i, plug in enumerate(chain.policies, start=len(builtins)):
        table.add_row(str(i), type(plug).__name__, "config")
    Console().print(table)


@policy_group.command(name="test", help="Dry-run a message through the chain.")
@click.argument("api_key", required=True, type=str)
@click.argument("msg_type", required=True, type=str)
def policy_test(api_key, msg_type):
    """Construct a fake ``Message`` of ``msg_type``, look up the client by
    ``api_key``, run the full chain (built-in policies + configured
    plugins), and print the verdict."""
    from ovos_bus_client.message import Message
    from hivemind_core.policy import (DefaultSessionPolicy,
                                      MessageTypeACLPolicy, PolicyChain)
    db = ClientDatabase()
    client = db.get_client_by_api_key(api_key)
    if client is None:
        click.echo(f"no client found for api_key={api_key!r}", err=True)
        raise click.Abort()
    cfg = get_server_config()
    policies = [MessageTypeACLPolicy(), DefaultSessionPolicy()]
    try:
        chain = PolicyChain.from_config(cfg)
        policies.extend(chain.policies)
    except Exception as e:
        click.echo(f"chain build failed: {e}", err=True)
    full_chain = PolicyChain(policies=policies)
    msg = Message(msg_type, {}, {})
    verdict = full_chain.review(msg, client)
    click.echo(json.dumps({
        "denied": verdict.denied,
        "code": verdict.code,
        "reason": verdict.reason,
        "data": verdict.data,
        "mutations": [type(m).__name__ for m in verdict.mutations],
    }, indent=2, default=str))


if __name__ == "__main__":
    hmcore_cmds()

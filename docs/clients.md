# Add and manage clients
<!-- agent-hint
covers: the hivemind-core CLI commands that add, list, change and remove clients
source: hivemind_core/scripts.py, hivemind_core/database.py
generated: no
verify: for c in $(grep -o '^\$ hivemind-core [a-z-]*' docs/clients.md | awk '{print $3}' | sort -u); do hivemind-core $c --help >/dev/null 2>&1 || exit 1; done
see: configuration.md
-->

A client is one row in the server database. A satellite, a bridge or a lower server uses the access key and the password of its row to connect. This page shows how to add a client, grant it message types, list the clients and reset a client after it changes its key.

## Example

```text
$ hivemind-core add-client --name kitchen --password correct-horse-battery-staple-91 --access-key 0123456789abcdef0123456789abcdef --allow ovos.utterance.handle --allow recognizer_loop:utterance
Database backend: SQLiteDB
Credentials added to database!

Node ID: 1
Admin Privileges: False
Friendly Name: kitchen
Access Key: 0123456789abcdef0123456789abcdef
Password: correct-horse-battery-staple-91
Allowed Message Types: ovos.utterance.handle, recognizer_loop:utterance
```

The commands also write log lines to the terminal. The examples on this page omit them.

A command that cannot save its change prints `Error: the database did not save the change` and exits with code 1.

## Steps

### Add a client

1. Run `add-client`. Without `--access-key` and `--password`, the server makes random values:

   ```text
   $ hivemind-core add-client --name living-room
   Database backend: SQLiteDB
   Credentials added to database!

   Node ID: 2
   Admin Privileges: False
   Friendly Name: living-room
   Access Key: 8af90631d5f749b60adaf00370585d6f
   Password: b51a87e4d998a59a7382625b1cb20bd4
   Allowed Message Types: (none — the client is DENIED on every message)

   NOTE: Allowed message types is empty — this client will be DENIED on every message.
         Grant access explicitly, e.g.:
         hivemind-core allow-msg ovos.utterance.handle recognizer_loop:utterance 2
         (a client is admitted on the exact topic it sends: ovos.utterance.handle is
         the current name, recognizer_loop:utterance the legacy one)
         (admin status does not exempt a client from the message type whitelist)
   ```

2. Give the access key and the password to the client. For the text client, run `hivemind-client --app living-room set-identity --key ACCESS_KEY --password PASSWORD --host 127.0.0.1 --port 5678 --siteid living-room`, then `hivemind-client --app living-room terminal`. [Install and run a server](install-and-run.md) shows these steps.

3. Grant the message types that the client sends. A client with no types gets a `hive.policy.denied` reply to each message. [Policies and ACLs](policies.md) explains the whitelist.

   ```text
   $ hivemind-core allow-msg speak 1
   Allowed 'speak' for kitchen
   ```

   With two or more arguments, the last argument is the client. `allow-msg ovos.utterance.handle speak 1` grants two types to client 1.

The server refuses a password that is easy to guess:

```text
$ hivemind-core add-client --name weak --password abc
Usage: hivemind-core add-client [OPTIONS]
Try 'hivemind-core add-client --help' for help.

Error: Invalid value for --password: password is too guessable (~4 bits of resistance; 40 required). Sequences like "abc" or "6543" are easy to guess. Use a longer passphrase, or NoiseHandShake with a high-entropy secret. Pass min_bits=0 to bypass this check (not recommended).
Pass --allow-weak-password to override.
```

The limit is `min_password_bits` in `server.json`.

### List the clients

```text
$ hivemind-core list-clients
                             HiveMind Credentials:
┏━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ ID ┃    Name     ┃         Access Key          ┃          Password           ┃
┡━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ 1  │   kitchen   │ 0123456789abcdef0123456789… │ correct-horse-battery-stap… │
│ 2  │ living-room │ 8af90631d5f749b60adaf00370… │ b51a87e4d998a59a7382625b1c… │
└────┴─────────────┴─────────────────────────────┴─────────────────────────────┘
```

The table cuts long values to the terminal width. `export-clients --path clients.csv` writes the full values to a CSV file.

The name, the access key or the password of a client can contain control characters, which can clear or change the text in your terminal. The commands show the control characters of a stored client as codes, for example `\n` or `\u001b`. A command does not accept such a code as an access key. Use the ID of the client. `export-clients` writes the characters unchanged, so always use `--path`. Without it, the command prints to the terminal.

If the list shows a client that you do not know, another person can possibly read and write the client database. [Remove the client](#remove-a-client). Then find out who has access to the database, and replace the credentials of your other clients. [Files](install-and-run.md#files) gives the path of the database.

### Change permissions

```text
$ hivemind-core blacklist-escalate 1
Blacklisted 'ESCALATE' messages for kitchen
$ hivemind-core make-admin 2
Gave administrator powers to living-room
$ hivemind-core blacklist-intent weather.intent 1
Blacklisted 'weather.intent' for kitchen
```

The server reads the permissions of a connected client from the database again, at most 5 seconds after a change. The client does not need to reconnect.

### Reset the Noise pin

The server records the Noise static key of a client on its first handshake (the pin). When a client is reinstalled or moves to other hardware, its key changes, and the server refuses it. The server log names the command to run. After you make sure that the change is real, clear the pin:

```text
$ hivemind-core reset-noise-pin 1
Forgot the pinned Noise key for kitchen. Its next connection will pin the key it presents.
```

When no pin is recorded, the command prints `kitchen has no pinned Noise key — nothing to reset`. [Security model](security.md) explains the pin.

### Remove a client

```text
$ hivemind-core delete-client 1 --yes
Revoked credentials!

Node ID: 1
Friendly Name: kitchen
Access Key: 0123456789abcdef0123456789abcdef
Password: correct-horse-battery-staple-91
```

The ID stays in the list with the access key `revoked`, and no client can connect with it. The name and the password are erased. Without `--yes`, the command asks for confirmation. When more than one id has the same access key, the command revokes all of them and prints the other ids. If the database refuses a write, the command stops with an error. Repeat the same command to revoke the ids that remain.

A connected client loses its connection too, with close code 1008 and the reason `invalid api key`. This occurs at its next message. The server also checks all connected clients every `revoke_check_interval` seconds (default `30`), so an idle client loses its connection on every transport. The server can use a client row for 5 seconds before it reads it again for a message.

The same occurs when the access key of a client changes in the database, for example in an admin panel, or when its id gets another client. The connection used the old key, so the server closes it. The client then cannot connect until it has the new key.

## Reference

`NODE_ID` is the value in the `ID` column of `list-clients`. Each command that takes `NODE_ID` also accepts the full access key. `policy test` accepts only the access key. If one client has the ID `1` and another client has the access key `1`, the value `1` selects the client with the ID `1`. Without `NODE_ID`, the command shows the clients and asks for an ID.

If a `NODE_ID` starts with `-`, put `--` before it, and put all options before `--`. This command removes the client with the ID `-1`: `hivemind-core delete-client --yes -- -1`.

Run `hivemind-core <command> --help` for the options of a command.

| Command | Effect |
| :--- | :--- |
| `add-client` | add a client; options `--name`, `--access-key`, `--password`, `--admin`, `--metadata`, `--allow`, `--allow-weak-password` |
| `list-clients` | print a table of the clients |
| `export-clients --path FILE` | write the clients with their full credentials to a CSV file |
| `rename-client NODE_ID --name NAME` | change the name of a client |
| `delete-client NODE_ID [--yes]` | remove a client |
| `allow-msg TYPE... NODE_ID` | add message types to the whitelist |
| `blacklist-msg TYPE NODE_ID` | remove a message type from the whitelist |
| `allow-broadcast`, `blacklist-broadcast` | set the BROADCAST permission |
| `allow-propagate`, `blacklist-propagate` | set the PROPAGATE and CASCADE permission |
| `allow-escalate`, `blacklist-escalate` | set the ESCALATE and QUERY permission |
| `make-admin`, `revoke-admin` | set the admin flag |
| `blacklist-skill`, `allow-skill` | edit `skill_blacklist` in the client metadata |
| `blacklist-intent`, `allow-intent` | edit `intent_blacklist` in the client metadata |
| `set-metadata NODE_ID` | set client metadata: `--metadata JSON`, `--key K --value V`, or `--unset K` |
| `reset-noise-pin NODE_ID` | forget the pinned Noise static key of a client |
| `derive-psk --password P --node-id ID` | print the Noise pre-shared key for a device that cannot run argon2id |
| `migrate-db --from MODULE --to MODULE [--replace]` | copy all clients to another database backend; the source stays as it is. A client that the target already holds keeps the values of the target, and the command prints the names of the fields that differ. The command stops and writes nothing when the target holds another access key under the same id, or the same access key under another id. With `--replace`, the values of the source replace the values of the target, and the target keeps each access key under one id only |
| `policy list`, `policy test ACCESS_KEY TYPE` | show the policy chain, or test one message type for one client |
| `print-config` | print the configuration |
| `listen` | start the server |

A client row starts with these values:

| Field | Start value |
| :--- | :--- |
| `allowed_types` | empty, or the `--allow` values |
| `is_admin` | `False` |
| `can_broadcast` | `True` (BROADCAST also needs `is_admin`) |
| `can_propagate` | `True` |
| `can_escalate` | `True` |

---
[← Install and run](install-and-run.md) · [Home](index.md) · [Configuration →](configuration.md)

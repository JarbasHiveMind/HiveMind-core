# Configuration reference
<!-- agent-hint
covers: every key of server.json, its default and its effect
source: hivemind_core/config.py:_DEFAULT, hivemind_core/config.py:_default_database, hivemind_core/config.py:get_server_config, hivemind_core/scripts.py:set_bind_host
generated: no
verify: python3 -c "import re,sys; from hivemind_core.config import _DEFAULT; doc=open('docs/configuration.md').read().split('\n### Top-level keys\n')[1].split('\n### Handshake')[0]; keys=set(re.findall(r'^\| \`([a-z_]+)\`', doc, re.M)); want=set(_DEFAULT)|{'database'}; sys.exit(0 if keys==want else 1)"
see: security.md
-->

The server reads one JSON file, `~/.config/hivemind-core/server.json`. This page lists each top-level key with its default value. The defaults are in `hivemind_core/config.py`.

## Example

This `server.json` changes the WebSocket port and lowers the rate limit for each access key. The server adds the default value of each key that the file does not set.

```json
{
  "network_protocol": {
    "hivemind-websocket-plugin": {
      "host": "0.0.0.0",
      "port": 5700
    }
  },
  "handshake_failures_per_key": 3
}
```

To see the result, run `hivemind-core print-config`.

## Steps

1. Stop the server.
2. Edit `~/.config/hivemind-core/server.json`. The file can hold comments.
3. Run `hivemind-core print-config` to make sure that the server reads the file.
4. Start the server with `hivemind-core listen`.

## How the server reads the file

- When the file does not exist, the server writes it with the defaults. In `network_protocol`, it writes only the transports that are installed.
- When the file is not valid JSON, or is not a JSON object, each command stops with an error. The server does not change the file. Fix the file, or remove it to start from the defaults.
- A top-level key that the file does not set gets its default value.
- In a block that names a `module` (`agent_protocol`, `binary_protocol`, `database`), a missing sub-key gets its default value. In `network_protocol`, the sub-keys are the set of transports that start, so the server adds no transport.
- The `upstream` block always gets each sub-key that it does not set.
- The server ignores `policy.fail_open` and writes a warning to the log. The policy chain always fails closed.

## Reference

### Top-level keys

| Key | Default | Effect |
| :--- | :--- | :--- |
| `binarize` | `false` | offer the binary framing of HiveMind messages |
| `allowed_encodings` | `["JSON-B64", "JSON-URLSAFE-B64", "JSON-B91", "JSON-Z85B", "JSON-Z85P", "JSON-B32", "JSON-HEX"]` | payload encodings that the server offers in the HANDSHAKE, in order of preference |
| `allowed_ciphers` | `["CHACHA20-POLY1305", "AES-GCM"]` | ciphers that the server offers in the HANDSHAKE |
| `min_password_bits` | `40` | the minimum guess resistance of a client password, in bits |
| `runtime_password_strength_check` | `true` | check the password again at each handshake |
| `agent_protocol` | `{"module": "hivemind-ovos-agent-plugin", "hivemind-ovos-agent-plugin": {"host": "127.0.0.1", "port": 8181}}` | the agent that receives the client messages |
| `binary_protocol` | `{"module": null}` | the handler for binary payloads; `null` writes each payload to the log only |
| `network_protocol` | see [Transports](#transports) | the transports that listen for clients |
| `database` | see [Database](#database) | the client database backend |
| `presence` | `{"enabled": true, "name": "HiveMind-Node", "zeroconf": true, "upnp": false}` | local network discovery; needs the `presence` extra |
| `rendezvous` | `{"enabled": false, "max_pending_per_mailbox": 256}` | hold messages for peers that are not online at the same time; needs `hivemind-rendezvous` |
| `upstream` | see [Upstream](#upstream) | a connection from this server to a server above it |
| `policy` | `{"chain": [{"module": "hivemind-ovos-agent-policy"}]}` | policy plugins after the built-in gates; see [Policies and ACLs](policies.md) |
| `utterance_transformers` | `{}` | OVOS utterance transformer plugins for client utterances |
| `metadata_transformers` | `{}` | OVOS metadata transformer plugins for client messages |
| `dialog_transformers` | `{}` | OVOS dialog transformer plugins for QUERY and CASCADE answers |
| `ping_flood_interval` | `30` | minimum seconds between two PING floods that this server sends to the mesh |
| `max_flood_hops` | `0` | hop ceiling for PROPAGATE and CASCADE (HIVEMIND-NODE-1 §4). The node handles a message whose `route` carries more hops than this, but does not forward it. A relay adds one hop on the way down and two hops on the way up. The ceiling also applies to a QUERY that the upstream server sends down. It does not bound BROADCAST, which records no relay hop. `0` sets no ceiling |
| `last_seen_update_interval` | `60` | minimum seconds between two writes of the `last_seen` time of one client, also after a write that failed; `0` writes on each message |
| `handshake_failures_per_key` | `5` | failed handshakes for one access key, inside the window, that block that key; `0` turns the limit off |
| `handshake_failures_per_ip` | `20` | failed handshakes from one source IP, inside the window, that block that IP; `0` turns the limit off |
| `handshake_failure_window` | `60` | the length of the window for the two limits above, in seconds |
| `malformed_message_limit` | `10` | malformed messages from one connection, inside the window, that get a reply; `0` answers all of them. See [Security model](security.md#malformed-messages) |
| `malformed_message_window` | `60` | the length of that window, in seconds |
| `handshake_timeout` | `120` | seconds that a connection has to complete its handshake; `0` sets no limit. See [Handshake time limit](#handshake-time-limit) |
| `revoke_check_interval` | `30` | seconds between two checks of the connected clients for a revoked access key; `0` makes no check. See [Remove a client](clients.md#remove-a-client) |

The `HIVEMIND_DISABLE_PASSWORD_STRENGTH_CHECK=1` environment variable also turns off the check at the handshake. The check at `add-client` always applies.

A transformer plugin loads only when its name is a key of its block, for example `"utterance_transformers": {"ovos-utterance-corrections-plugin": {}}`. A transformer in the server applies to each client of the server, and a client sees its own utterance after the change. When OpenVoiceOS or a binary plugin runs the same transformer, the text is changed two times.

### Handshake rate limit

The server counts failed handshakes for each access key and for each source IP. When a count reaches its limit inside `handshake_failure_window`, the server refuses each handshake from that key or that IP until the oldest failure leaves the window. A successful handshake does not reset a count. The two limits must be non-negative integers. The server refuses other values with a `ValueError`. [Security model](security.md#handshake-rate-limit) explains the defence.

### Handshake time limit

The server closes a connection that does not complete its handshake inside `handshake_timeout`, with close code 1013. The client can connect again. A closed connection of this kind does not count as a failed handshake, unless the server already sent its part of the Noise handshake.

The first connection of a client includes the calculation of a key from the password. The Python client deletes this key when the connection closes before the end of the handshake, and starts the calculation again at the next attempt. A device that needs more time than the limit therefore never connects.

Set a longer limit in these cases:

- The device needs more than 120 seconds for the key. The calculation uses 64 MiB of memory, so a slow board with little free memory is the most probable case. On the websocket, change the keepalive too: see [Slow devices on the websocket](#slow-devices-on-the-websocket).
- The transport delivers messages slowly, such as one that reads a mailbox. The server sends its parameters, and two or three handshake messages follow, one after the other. The limit must cover the delay of all of them.

Set `0` when the delay of the transport has no known limit. A connection with a valid access key and no password then stays open until the transport closes it.

A negative value, or a value that is not a number, is not a limit. The server then uses 120 seconds and logs a warning at the start.

#### Slow devices on the websocket

The client does not answer a ping while it calculates the key. The websocket keepalive therefore closes the connection of a slow device before `handshake_timeout` does, and a longer `handshake_timeout` alone does not help. With the default values, a device that needs 70 seconds for the key never connects.

Two settings control the keepalive. The server and the client each have their own values:

| Setting | Server default | Python client default | Meaning |
| :--- | :--- | :--- | :--- |
| `websocket_ping_interval` | `30` | `25` | seconds between two pings; `0` sends no pings |
| `websocket_ping_timeout` | `20` | `10` | seconds to wait for the answer to a ping |

For a slow device, set `websocket_ping_interval` to more than the time of the key calculation, on the server and on the client. No ping then falls into the calculation. Increase `websocket_ping_timeout` too when the answers are slow, but keep it shorter than the interval.

- On the server, both are keys of the `hivemind-websocket-plugin` block in `network_protocol`.
- On the Python client, both are arguments of `HiveMessageBusClient`. The client also reads the environment variables `HIVEMIND_WEBSOCKET_CLIENT_PING_INTERVAL` and `HIVEMIND_WEBSOCKET_CLIENT_PING_TIMEOUT`.

### Transports

`network_protocol` maps each transport name to its settings. Each name in the block starts one transport.

| Transport | `host` | `port` | `ssl` | `cert_dir` | `cert_name` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `hivemind-websocket-plugin` | `0.0.0.0` | `5678` | `false` | `~/.local/share/hivemind` | `hivemind` |
| `hivemind-http-plugin` | `0.0.0.0` | `5679` | `false` | `~/.local/share/hivemind` | `hivemind` |

`hivemind-http-plugin` needs the `hivemind-http-protocol` package. When a transport in the block is not installed, the log names the package to install, and the other transports start. When no transport starts, the server stops.

#### Bind to a private address

To bind the enabled WebSocket and HTTP listeners to a local address, run as the
user that runs the server:

```bash
hivemind-core set-bind-host 10.2.0.1
```

The command saves `network_protocol.<transport>.host` in `server.json`. It keeps
ports, TLS settings, the agent connection, and custom transport settings. It
updates only enabled HTTP and WebSocket transports; it does not enable a missing
transport. Restart the server to apply the change.

On first use, the command creates the configuration with the requested address
in one save. If an existing file omits `network_protocol`, the command uses the
same installed-transport defaults as the server. An explicit empty object keeps all
transports disabled; a present but malformed value produces an error without
changing the file. Other saved values are preserved without filling in runtime
defaults. Saving rewrites JSON formatting and removes comments; the command warns
on stderr when comments are present. Edit the file manually to keep them. The command
rejects changes detected between reading and saving the file. Finish manual edits
before running it: external editors do not share a lock with the command.

Use an address assigned to the host, such as `10.2.0.1`, rather than the subnet
`10.2.0.0/16`. IPv6 literals such as `::1` are also accepted. Binding selects the
local listening address; it does not restrict client source addresses to a subnet.
Before saving, the command tries a TCP bind to that address on an ephemeral port
in its current network namespace. A failed check leaves the configuration untouched.
For an interface that will come up later, or a different target namespace, use
`hivemind-core set-bind-host --force 10.2.0.1` to skip this check. Address syntax and
configuration validation still apply. The check does not reserve the listener
ports or guarantee address availability at startup: if the address is unavailable
when the server starts, that listener cannot bind.

To use different addresses for HTTP and WebSocket, edit each transport's `host`
in `server.json`. Set `0.0.0.0` explicitly to listen on every IPv4 interface again.

For a running, host-networked Podman container named `hivemind_listener`:

```bash
podman exec hivemind_listener hivemind-core set-bind-host 10.2.0.1
podman restart hivemind_listener
ss -ltn | grep -E ':(5678|5679)\b'
```

The listening addresses should be `10.2.0.1`, rather than `0.0.0.0`. A container
with its own network namespace must use an address available inside that namespace.
Health checks that connect to `127.0.0.1` must use the new listening address too.
Mount the server user's `$XDG_CONFIG_HOME/hivemind-core` directory (by default,
`~/.config/hivemind-core`) on persistent storage so the setting survives container
recreation. Mounting only `~/.config/hivemind` does not persist `server.json`.

### Database

A fresh install uses SQLite:

```json
"database": {
  "module": "hivemind-sqlite-db-plugin",
  "hivemind-sqlite-db-plugin": {"name": "clients", "subfolder": "hivemind-core"}
}
```

When `~/.local/share/hivemind-core/clients.json` exists and `clients.db` does not, the default is `hivemind-json-db-plugin` with the same settings. To move the clients to SQLite, run `hivemind-core migrate-db --to hivemind-sqlite-db-plugin`, then set `database.module`.

### Upstream

| Sub-key | Default | Effect |
| :--- | :--- | :--- |
| `enabled` | `false` | connect to a server above this one |
| `host` | `127.0.0.1` | the host of the upper server |
| `port` | `5678` | the port of the upper server |
| `key` | `""` | the access key that the upper server gave to this server |
| `password` | `""` | the password that the upper server gave to this server |
| `ssl` | `false` | use `wss://` instead of `ws://` |
| `self_signed` | `true` | accept a self-signed certificate from the upper server |

Make the credentials on the upper server with `hivemind-core add-client`.

---
[← Clients](clients.md) · [Home](index.md) · [Security model →](security.md)

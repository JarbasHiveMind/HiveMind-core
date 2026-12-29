# Troubleshooting
<!-- agent-hint
covers: the server log messages and client replies that operators meet, with the cause and the fix of each
source: hivemind_core/protocol.py, hivemind_core/service.py, hivemind_core/config.py:ServerConfigError, hivemind_core/policy.py
generated: no
verify: for s in 'contradicts the pinned key' 'too many failed handshakes' 'requires protocol v3' 'No network protocols were loaded' 'is not valid JSON' 'installing DenyAllPolicy' 'could not generate a node public key'; do grep -rqF "$s" hivemind_core || exit 1; grep -v "^verify:" docs/troubleshooting.md | grep -qF "$s" || exit 1; done
see: contributing.md
-->

This page lists the problems that operators meet most, with the log text or the reply that shows each one. The server log is `~/.local/state/mycroft/hivemind.log`.

## Example

A satellite connects, but nothing happens when it speaks. Test its access key against the policy chain:

```text
$ hivemind-core policy test 8af90631d5f749b60adaf00370585d6f ovos.utterance.handle
{
  "denied": true,
  "code": "acl_disallowed_type",
  "reason": "ovos.utterance.handle not in allowed_types",
  "data": {
    "msg_type": "ovos.utterance.handle",
    "allowed": []
  },
  "mutations": []
}
```

The client has no message types. Grant them with `hivemind-core allow-msg ovos.utterance.handle recognizer_loop:utterance 2`.

## Steps

1. Find the symptom in the table below.
2. Do the fix.
3. Test again with `hivemind-core policy test <access key> <type>`, or connect the client again.

## Reference

### Connection and handshake

| Log text or close reason | Cause | Fix |
| :--- | :--- | :--- |
| `client Noise static key contradicts the pinned key` | the client presents a Noise static key that is different from the pin | when the client was reinstalled or moved, run `hivemind-core reset-noise-pin <id>`; otherwise find the device that uses the credentials |
| `too many failed handshakes` | the access key or the IP reached the handshake rate limit | make sure that the client has the correct password, then wait for `handshake_failure_window` seconds |
| `handshake not complete in time` | the client did not complete the handshake inside `handshake_timeout` | increase `handshake_timeout` when the log shows this for a slow device at each attempt; otherwise do nothing, the client connects again without help |
| a slow device never connects on the websocket, and the log does not show `handshake not complete in time` | the device does not answer a ping while it calculates its key, so the keepalive closes the connection first | set longer values for `websocket_ping_interval` and `websocket_ping_timeout` on the server and on the client, see [Slow devices on the websocket](configuration.md#slow-devices-on-the-websocket) |
| `this node requires protocol v3 (the Noise handshake)` | the client cannot do the Noise handshake, or it gave no password | upgrade the client library (`hivemind-bus-client`) |
| `pattern/suite not offered` | the client picked a Noise pattern or suite that the server did not offer | upgrade the client library |

A wrong password fails on the client side. The server sees a client that closes the connection during the handshake, and counts a failed handshake. Compare the password on the client with the output of `hivemind-core export-clients`.

### Messages

| Reply or log text | Cause | Fix |
| :--- | :--- | :--- |
| `hive.policy.denied`, code `acl_disallowed_type` | the type is not in `allowed_types` | `hivemind-core allow-msg <type> <id>`, with the id of the client that the log names in `policy denied '<type>' from <client>`. For an INTERCOM through a relay, this is the relay |
| `hive.policy.denied`, code `session_id_default_forbidden` | a non-admin client used the `default` session | send another session id, or make the client an admin |
| `hive.policy.denied`, code `backend_unavailable` | the agent bus is not available | start the agent; for OpenVoiceOS, the message bus on `127.0.0.1:8181` |
| `hive.policy.denied`, code `policy_chain_unavailable` | the policy chain did not build | read the log line `failed to build policy chain; installing DenyAllPolicy fallback`, then fix `policy.chain` |
| close code 4003 | the client sent BROADCAST, PROPAGATE, ESCALATE, QUERY or CASCADE without the permission. A satellite also sends a PROPAGATE by itself, as the answer to a PING | grant it with `allow-broadcast`, `allow-propagate` or `allow-escalate`; BROADCAST also needs `make-admin`. If you removed the permission on purpose, the code is correct (see [Stop a satellite of the relay](security.md#stop-a-satellite-of-the-relay)) |
| `INTERCOM signature verification failed for <client>` | the server does not know the INTERCOM key of the sender. `<client>` delivered the message: it is the relay when the sender is behind a relay | for a satellite behind a relay, do the steps in [INTERCOM through a relay](security.md#intercom-through-a-relay). For a satellite that was reinstalled, that first connected with another `--app` name, or that got the same access key again after `delete-client`: delete the client, add it with a new access key and do the steps again. The client then has a new id, which needs its permissions again. For a client that you deleted on purpose, do not add it again |
| `INTERCOM of '<satellite>' relayed by <relay> dropped: ...` | the satellite has no right to this message. The end of the line gives the reason. When more than one client has the key of the satellite, the log has one such line for each. When one of them has the right, the message arrives and the log has no such line | for a type, `hivemind-core allow-msg <type> <id>` with the id of the satellite on the main server. For an administrator relay, `hivemind-core revoke-admin <id>` with the id of the relay |

### Start-up

| Log text or error | Cause | Fix |
| :--- | :--- | :--- |
| `... is not valid JSON ...` | `server.json` does not parse | fix the file, or remove it to start from the defaults; the server does not change it |
| `network transport '<name>' is enabled in server.json (network_protocol) but is not installed` | a transport in `network_protocol` is not installed | install the package that the message names, or remove the key |
| `No network protocols were loaded. Exiting service.` | no transport started | install `hivemind-websocket-protocol`, or fix `network_protocol` |
| `could not generate a node public key, continuing without one` | the server has no node identity and cannot write one | the server accepts clients, but other nodes cannot map it or address it by INTERCOM; the traceback under the line names the identity file and the `hivemind-client set-identity` command that sets it |
| `policy.fail_open is no longer honoured` | `server.json` holds the key `policy.fail_open` | remove the key |

### Bus events

The server sends these messages on the agent bus. Use them to watch connections from an agent or a skill.

| Message | Data |
| :--- | :--- |
| `hive.client.connect` | `key`, `peer`, `session_id` |
| `hive.client.disconnect` | `key`, `peer` |
| `hive.client.connection.error` | `error`, `peer` |

`key` is the access key, and two connections can share it. `peer` is different for each connection.

The server sends `hive.client.connect` when the handshake of the client is complete. A connection that closes before that gives no `hive.client.connect` and no `hive.client.disconnect`. The `on_connect` and `on_disconnect` callbacks of the plugins obey the same rule.

---
[← Plugins](plugins.md) · [Home](index.md) · [Contributing and tests →](contributing.md)

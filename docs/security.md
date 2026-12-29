# Security model
<!-- agent-hint
covers: how the server authenticates a client and encrypts the session (Noise XXpsk2/KKpsk0), the key pin, the handshake rate limit and the inbound gates
source: hivemind_core/protocol.py:handle_new_client, hivemind_core/protocol.py:handle_noise_handshake_message, hivemind_core/protocol.py:HandshakeFailureLimiter, hivemind_core/protocol.py:handle_message, hivemind_core/policy.py
generated: no
verify: python3 -c "import sys; from hivemind_bus_client.noise import NOISE_PATTERNS, NOISE_SUITES; doc=open('docs/security.md').read(); sys.exit(0 if all(x in doc for x in NOISE_PATTERNS+NOISE_SUITES) else 1)"
see: policies.md
-->

This page explains how the server decides who can connect and what a connected client can send. Read it before you put a server on a network that you do not control.

## Example

A client that connects with a known access key and the correct password gets an encrypted session. The server log shows the handshake. With a wrong password, the handshake fails on the client side, and the server counts a failed handshake.

```mermaid
sequenceDiagram
    participant C as Client
    participant H as Server
    C->>H: connect with access key
    H->>H: look up the access key in the client database
    H->>C: HELLO (node identity)
    H->>C: HANDSHAKE (Noise patterns, suites, encodings)
    C->>H: Noise message 1 (pattern and suite)
    H->>H: rate limit check, PSK from the password
    H->>C: Noise message 2
    C->>H: Noise message 3 (XXpsk2 only)
    H->>H: compare the client static key with the pin
    Note over C,H: encrypted Noise session
```

## The layers

### Access key and password

Each client has an access key and a password in the client database (see [Clients](clients.md)). The access key names the client. The server refuses an unknown access key before any handshake. The password is the shared secret. It never travels on the wire: both sides derive a 32-byte pre-shared key (PSK) from it with argon2id, salted with SHA-256 of the server node identity.

The server refuses a guessable password at `add-client` (`min_password_bits`, default 40). It checks again at each handshake, unless `runtime_password_strength_check` is `false` or `HIVEMIND_DISABLE_PASSWORD_STRENGTH_CHECK=1` is set.

### Noise handshake

The Noise handshake is the only key exchange. A connection that cannot do it gets close code 1008 with the reason `this node requires protocol v3 (the Noise handshake)`. The server offers two patterns and two suites:

| Pattern | When the server offers it |
| :--- | :--- |
| `XXpsk2` | always |
| `KKpsk0` | only when the server has a pinned static key for this client |

| Suite |
| :--- |
| `25519_ChaChaPoly_SHA256` |
| `25519_AESGCM_SHA256` |

The client is the Noise initiator and picks one pattern and one suite from the offer. A pattern or a suite that the server did not offer fails the handshake. The Noise prologue binds the HELLO and HANDSHAKE payloads, so a change to the offer on the wire fails the handshake. A wrong password gives a wrong PSK, and the handshake fails.

After the handshake, the Noise cipher states encrypt each frame. A frame in clear text that is not HELLO or HANDSHAKE closes the connection. A connection becomes a member of the mesh with the HELLO that it sends inside the Noise session. Before that it receives only the HELLO and the HANDSHAKE of the server: no broadcast, no routed message and no reply. The server ignores a HELLO in clear text. The `ssl` option of a transport adds TLS on the socket. TLS does not replace the Noise session, and the server does not need it.

### Static key pin

On the first XXpsk2 handshake of a client, the server records the Noise static public key of that client in its database row (`noise_pubkey` in the metadata). This is trust on first use. Each later handshake must present the same key. When the key is different, the server stops the handshake and logs this text:

```text
client Noise static key contradicts the pinned key. If this client was reinstalled or moved to new hardware, clear the pin with 'hivemind-core reset-noise-pin <id>' and let it pair again; otherwise another node is answering for it
```

Run `reset-noise-pin` only when you know that the client changed. The pin is the check that stops a second device that has the credentials of the client.

When the server cannot read the pin from the database, it refuses the connection with close code 1011 and the reason `client database unavailable`. The client then tries again. The server never reads a database error as "no pin".

The `pubkey` in the HELLO of a client is a second pin, for INTERCOM signatures. The server accepts only the PEM text of an RSA public key there. It ignores any other value, and it treats an empty string as "no key".

### INTERCOM through a relay

An INTERCOM is a message that only the node it is addressed to can read. A relay is a server that is also a client of another server, here the main server (see [Upstream](configuration.md#upstream)). A satellite behind a relay can send an INTERCOM to the main server, and the relay cannot read it.

Before you use it, know these limits:

- An application must send the INTERCOM. No `hivemind-client` command does it.
- The satellite gets no answer, and the relay can read the answer (see [Who can read the answer](#who-can-read-the-answer)).
- The relay and its other satellites can make the main server run the message again (see [Who can run the message again](#who-can-run-the-message-again)). Do not permit a message type when a second run can do harm. For example, `recognizer_loop:utterance` can carry a command that opens a door.

The main server must know the INTERCOM key of the satellite, which is not its access key. The satellite sends that key when it connects to the main server directly:

1. Find the client of the satellite on the main server with `hivemind-core list-clients`. If the satellite has a client there, use it, and do not add the satellite again. If not, add one: `hivemind-core add-client --name kitchen`. Do not give a deleted client its old access key again, because the server can then fail to store the INTERCOM key.
2. On the main server, permit the message type for the client of the satellite and for the client of the relay. For the type `recognizer_loop:utterance`, run `hivemind-core allow-msg recognizer_loop:utterance <id>` once for each id.
3. Write down the credentials, the host and the port that the satellite uses for the relay, because this step replaces them and step 4 needs them. On the satellite, store the credentials for the main server and connect one time. Use the `--app` name that the satellite already uses:

   ```bash
   hivemind-client --app kitchen set-identity --key ACCESS_KEY --password PASSWORD --host MAIN_SERVER --port 5678 --siteid kitchen
   hivemind-client --app kitchen test-identity
   ```

4. Run `set-identity` again with the credentials, the host and the port that the satellite uses for the relay, and with the same `--app` name.

Each `--app` name has its own keys. Both servers must know the satellite by the keys of the same name. A server that knows it by another name refuses it with `client Noise static key contradicts the pinned key`. On that server, delete the client and add it with a new access key. If that is the main server, do steps 2 to 4 again, because the client has a new id. If it is the relay, do step 4 with the new credentials, and give the new client its permissions on the relay again. `reset-noise-pin` is not sufficient on the main server, because it does not clear the INTERCOM key.

To send an INTERCOM, an application calls `HiveMessageBusClient.emit_intercom` with the identity of that `--app` name. It addresses the message with the public key of the main server, which is `public_key` in `~/.config/hivemind/hivemind-core/_identity.json` there. When the message arrives, the log of the main server has the line `Forwarding message '<type>' to agent bus from client: <relay>`.

The main server compares the signature of each INTERCOM with the keys that it knows. The message then needs the rights of the satellite and of the relay on the main server:

- It is a bus message (`BUS`).
- Its type is in the `allowed_types` of both.
- The relay is not an administrator, or the satellite is one too.

When more than one client has the key of the satellite, it is enough that one of them has all these rights.

The other limits, such as the skill blacklist, are those of the relay. An INTERCOM travels in a PROPAGATE or an ESCALATE, so the satellite needs that permission on the relay, and the relay needs it on the main server.

The satellite does not learn if the main server accepts or drops the message. The log of the main server gives the reason for a drop (see [Troubleshooting](troubleshooting.md#messages)).

#### Who can read the answer

The answer is not private. The `source` of the message is the relay, so the main server sends the answer to the relay, which can read it. The satellite does not get it. If the answer must be private, connect the satellite directly to the main server.

`emit_intercom` adds no session to the message. The message then runs with the session of the relay, with its language and location. An application can put the session of the satellite in the `context` of the message. The message then runs with that session, and the answer contains it, with the location of the satellite.

#### Who can run the message again

A node that has a copy of the INTERCOM can send it again, although it cannot read it. The signature shows which key signed the message. It does not show who wrote the message or when, and the main server does not recognise a copy. It runs the message each time. A copy has no end date. It stays valid while the main server knows the key of the satellite that signed it, and that satellite has the right to send the message.

A relay gives a PROPAGATE to all its satellites, so these nodes have a copy:

- The relay.
- Each other satellite of the relay, also one that is no client of the main server. It sends the copy through the relay, and it does not get the answer.
- A satellite that is also a client of the main server. It can send the copy directly, if that client has the right to send the message. The main server then sends it the answer.

When a second run can do harm, connect the satellite directly to the main server and send the message without an INTERCOM.

`emit_intercom` uses a PROPAGATE and has no option to change this. An application that builds the message itself can put the INTERCOM in an ESCALATE. The relay does not give an ESCALATE to its other satellites, so only the relay has a copy.

#### The cost of the signature

The main server compares the signature of a relayed INTERCOM with the key of each client, and other messages wait during that time. The time grows with the number of clients and with the size of the message. A satellite of the relay that is no client of the main server can cause this cost too.

These times are from a fast desktop processor, with 102 clients:

| Size of the message | Time for each message |
| :--- | :--- |
| small | 35 to 54 ms |
| 100 kB | 70 to 110 ms |
| 1 MB | 0.4 to 1.3 s |

#### Stop a satellite of the relay

On the relay, `hivemind-core blacklist-propagate <id>` and `hivemind-core blacklist-escalate <id>` stop a satellite that sends copies or causes too much cost. The two commands have side effects:

- `blacklist-propagate` also stops CASCADE, and `blacklist-escalate` also stops QUERY.
- The relay disconnects the satellite when it sends one of these messages without the permission.
- A satellite answers each PING with a PROPAGATE by itself. After `blacklist-propagate`, the relay thus disconnects it when another node of the mesh sends a PING.

A satellite that is also a client of the main server can still send a copy directly. To stop that, delete its client on the main server with `hivemind-core delete-client <id>`.

Do not use the two blacklist commands on the main server for the relay. The main server then disconnects the relay when the relay delivers such a message, so one satellite can cut off all the others.

### Handshake rate limit

The rate limit is a defence against password guesses. The server counts failed handshakes for each access key and for each source IP inside a sliding window. When a count reaches its limit, the server refuses the next handshake from that key or that IP before it sends Noise message 2. The refusal lasts until the oldest failure leaves the window. A successful handshake does not reset a count.

| Key | Default |
| :--- | :--- |
| `handshake_failures_per_key` | `5` |
| `handshake_failures_per_ip` | `20` |
| `handshake_failure_window` | `60` seconds |

A value of `0` turns that limit off. The server keeps the counts in memory, so a restart clears them.

### Malformed messages

After the handshake, a malformed message never closes the connection (HIVEMIND-MSG-1 §3). Only a malformed HELLO or HANDSHAKE does. The server drops the message, sends a reply and writes a log line.

A connection gets `malformed_message_limit` replies (default `10`) in a window of `malformed_message_window` seconds (default `60`). The server drops the further malformed messages of that window without a reply. It then writes one log line with their number, when the next window starts or when the client disconnects. Correct messages from the same connection are handled as usual. A message that the server cannot read at all counts too, and gets a log line but no reply.

A PING inside another message must name its flood and its peer, each with a text that is not empty. The server ignores any other PING: it sends no reply, does not forward it and does not count it (HIVEMIND-MSG-1 §4).

## Inbound gates

Each frame from a connected client passes these gates in this order. A frame that fails a gate goes no further.

```mermaid
flowchart TD
    A[frame from client] --> B{Noise session and readable frame?}
    B -- no --> X1[close connection]
    B -- yes --> C{payload can be rebuilt?}
    C -- no --> X2[hive.policy.denied: malformed_payload]
    C -- yes --> D{BROADCAST, PROPAGATE, ESCALATE, QUERY or CASCADE?}
    D -- yes, permission missing --> X3[close connection, code 4003]
    D -- no, or permitted --> E[session id mapped for non-admin clients]
    E --> F{policy chain}
    F -- deny --> X4[hive.policy.denied]
    F -- allow --> G[transformers, then the binary plugin or the agent]
```

1. **Session and frame.** A frame that the server cannot read before the Noise session exists, or a frame in clear text, closes the connection.
2. **Payload shape.** The payload of a message, and of each message inside it, must have the shape that its type requires. The same is true for the fields of the envelope that name peers and queries. A message that does not have this shape is dropped and gets a `hive.policy.denied` reply with code `malformed_payload`. The connection stays open. See [Malformed messages](#malformed-messages).
3. **Wrapper permissions.** The server reads the permissions of the client from the database again, at most 5 seconds old. BROADCAST needs `is_admin` and `can_broadcast`. PROPAGATE and CASCADE need `can_propagate`. ESCALATE and QUERY need `can_escalate`. A client that sends a wrapper without the permission is disconnected with close code 4003.
4. **Session mapping.** The server maps the session id of a non-admin client into a namespace of that connection, so one client cannot write to the session of another or to the `default` session. A HELLO session whose `session_id` is absent, empty or not a string keeps the session id of the connection, so only a HELLO that names `default` reaches it.
5. **Policy chain.** `MessageTypeACLPolicy`, then `DefaultSessionPolicy`, then the configured policies. A deny gets a `hive.policy.denied` reply. [Policies and ACLs](policies.md) explains the chain.

When the policy chain allows a message, the transformers run. The server then offers the message to the [binary plugin](plugins.md#binary-plugins). When the plugin does not take the message, the server sends it to the agent. When the agent bus is not available, the client gets a `hive.policy.denied` reply with code `backend_unavailable`, and the message is lost.

---
[← Configuration](configuration.md) · [Home](index.md) · [Policies and ACLs →](policies.md)

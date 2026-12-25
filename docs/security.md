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

An INTERCOM is a message that only the node it is addressed to can read. A relay is a server that is also a client of another server, here the main server. A satellite behind a relay can send an INTERCOM to the main server, and the relay cannot read it. This section is only about INTERCOM.

The main server must know the INTERCOM key of the satellite, which is not its access key. The satellite sends that key when it connects:

1. On the main server, run `hivemind-core add-client` for the satellite.
2. Connect the satellite directly to the main server with those credentials. It is enough that the connection succeeds once.
3. Connect the satellite to the relay again, with the credentials for the relay.

The main server compares the signature of each INTERCOM with the keys that it knows. The message then needs the rights of the satellite and of the relay on the main server:

- It is a bus message (`BUS`).
- Its type is in the `allowed_types` of both. `hivemind-core allow-msg <type> <id>` adds a type.
- The relay is not an administrator, or the satellite is one too.

The other limits, such as the skill blacklist, are those of the relay. An INTERCOM travels in a PROPAGATE or an ESCALATE, so the satellite needs that permission on the relay, and the relay needs it on the main server.

The `source` of the message is the relay. An answer goes to the relay, which can read it, and not to the satellite. The satellite also gets no reply when the main server drops the message. The log of the main server gives the reason (see [Troubleshooting](troubleshooting.md#messages)).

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

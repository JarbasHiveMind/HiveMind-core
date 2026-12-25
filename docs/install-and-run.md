# Install and run a server
<!-- agent-hint
covers: how to install hivemind-core, set an agent, start the server, connect a text client and read the log
source: pyproject.toml, hivemind_core/scripts.py:listen, hivemind_core/service.py:HiveMindService.run, hivemind_core/config.py:get_server_config
generated: no
verify: for c in $(grep -o '^ *hivemind-core [a-z][a-z-]*' docs/install-and-run.md | awk '{print $2}' | sort -u); do hivemind-core $c --help >/dev/null 2>&1 || exit 1; done
see: clients.md
-->

This page installs the server, gives it an agent and one client, and gets a first answer. The server listens for satellites on port 5678.

## Example

```text
== connected to HiveMind
Utterance:what time is it
Utterance:>  critical error, brain not available
```

A text client asked a question and the agent of the server answered. The answer comes after the next prompt. The test solver of this page picks one of three sentences (step 7).

## Steps

1. Make a virtual environment, activate it and install the packages. The server needs Python 3.11 or later. Install the prerelease. The stable 4.0.0 does not start with `bitstring` 5 or later: each command fails with `ImportError: cannot import name 'BitStream'`.

   ```bash
   uv venv
   . .venv/bin/activate
   uv pip install --prerelease=allow hivemind-core hivemind-persona-agent-plugin ovos-solver-failure-plugin
   ```

   With `pip`:

   ```bash
   python3 -m venv .venv
   . .venv/bin/activate
   pip install --pre hivemind-core hivemind-persona-agent-plugin ovos-solver-failure-plugin
   ```

   Activate the environment in each new terminal, or call the programs by path, for example `.venv/bin/hivemind-core`.

2. Set the agent. The agent answers the messages of the clients. This step uses the persona agent with `ovos-solver-failure-plugin`, which needs no account and no network service. It is a test solver, and its answer shows that the full path works. For real answers, put another solver plugin in the persona: see [hivemind-persona-agent-plugin](https://github.com/JarbasHiveMind/hivemind-persona-agent-plugin). For OpenVoiceOS as the agent, skip this step and see [Use OpenVoiceOS as the agent](#use-openvoiceos-as-the-agent).

   The command replaces an existing `server.json`:

   ```bash
   mkdir -p ~/.config/hivemind-core
   cat > ~/.config/hivemind-core/server.json <<'EOF'
   {
     "agent_protocol": {
       "module": "hivemind-persona-agent-plugin",
       "hivemind-persona-agent-plugin": {
         "persona": {"name": "MyAssistant", "solvers": ["ovos-solver-failure-plugin"]}
       }
     }
   }
   EOF
   ```

3. Add one client. The command prints the access key and the password. [Clients](clients.md) explains each field. Some log lines, warnings about `mycroft.conf` included, come first. You can ignore them.

   ```bash
   hivemind-core add-client --name kitchen
   ```

   ```text
   Database backend: SQLiteDB
   Credentials added to database!

   Node ID: 1
   Admin Privileges: False
   Friendly Name: kitchen
   Access Key: 5134b10349d7b30ab7e7c86a47e9dafc
   Password: c426b210c8a4358488a8072801fa8aaf
   Allowed Message Types: (none — the client is DENIED on every message)

   NOTE: Allowed message types is empty — this client will be DENIED on every message.
         Grant access explicitly, e.g.:
         hivemind-core allow-msg ovos.utterance.handle recognizer_loop:utterance 1
         (a client is admitted on the exact topic it sends: ovos.utterance.handle is
         the current name, recognizer_loop:utterance the legacy one)
         (admin status does not exempt a client from the message type whitelist)
   ```

4. Grant the message types that the client sends. Without this step, the server denies each question and the client gets no answer. A text client sends `recognizer_loop:utterance`. A voice satellite sends `ovos.utterance.handle`. The `1` is the Node ID from step 3.

   ```bash
   hivemind-core allow-msg ovos.utterance.handle recognizer_loop:utterance 1
   ```

   ```text
   Allowed 'ovos.utterance.handle' for kitchen
   Allowed 'recognizer_loop:utterance' for kitchen
   ```

5. Start the server.

   ```bash
   hivemind-core listen
   ```

   The server writes its log to the terminal and to `~/.local/state/mycroft/hivemind.log`. A start writes these lines, with others between them. Each line starts with the time and `HiveMind`.

   ```text
   hivemind_core.service:on_started - INFO - hivemind-core service started!
   hivemind_core.service:run - INFO - Agent protocol: PersonaAgentProtocol
   ovos_persona.solvers:load_plugins - INFO - loaded FailureChatEngine plugin: ovos-solver-failure-plugin
   hivemind_core.service:run - INFO - BinaryData protocol: BinaryDataHandlerProtocol
   hivemind_core.policy:from_config - INFO - loaded policy plugin: hivemind-ovos-agent-policy
   hivemind_core.service:run - INFO - Network protocol: HiveMindWebsocketProtocol
   hivemind_core.service:on_ready - INFO - hivemind-core service ready!
   hivemind_websocket_protocol:start_listener - INFO - ws listener started
   ```

6. Open a second terminal and activate the environment. Give the client its credentials. Put the values from step 3 in place of `ACCESS_KEY` and `PASSWORD`. `--app kitchen` gives this client its own identity file.

   ```bash
   . .venv/bin/activate
   hivemind-client --app kitchen set-identity --key ACCESS_KEY --password PASSWORD --host 127.0.0.1 --port 5678 --siteid kitchen
   hivemind-client --app kitchen test-identity
   ```

   `set-identity` prints a public key and the path of the identity file. `test-identity` prints:

   ```text
   == Identity successfully connected to HiveMind!
   ```

7. Ask a question. Type it and press Enter. The solver answers each question with one of three fixed sentences: `404 brain not found`, `please install a brain before asking me questions` or `critical error, brain not available`. They are the test answers of this solver and no error of the server. Press Ctrl+C to leave the client.

   ```bash
   hivemind-client --app kitchen terminal
   ```

   ```text
   == connected to HiveMind
   Utterance:what time is it
   Utterance:>  critical error, brain not available
   ```

8. To stop the server, press Ctrl+C in its terminal. The log shows `hivemind-core is shutting down...`.

To see the configuration that the server uses, run `hivemind-core print-config`. A file that sets only `agent_protocol` leaves the other keys at their defaults. The server enables only the network transports that are installed. With only the dependencies of `hivemind-core`, that is the WebSocket transport on `0.0.0.0:5678`.

## A client on a second machine

The client program `hivemind-client` comes with `hivemind-bus-client`. On the second machine, install it in a virtual environment:

```bash
uv venv
. .venv/bin/activate
uv pip install --prerelease=allow hivemind-bus-client
```

With `pip`, use `python3 -m venv .venv` and `pip install --pre hivemind-bus-client`. Then do steps 6 and 7 with the address of the server in place of `127.0.0.1`.

## A question gets no answer

`test-identity` checks the connection and the credentials only. It passes also when no agent answers. In the client, a question with no answer shows nothing. Read the server log:

| Log line contains | Cause | Fix |
| :--- | :--- | :--- |
| `policy denied 'recognizer_loop:utterance'` | the client has no permission for the message type | run `allow-msg` (step 4) |
| `the agent bus is unreachable: OVOS messagebus is not connected` | the agent is OpenVoiceOS and it does not run | start OpenVoiceOS, or set another agent (step 2) |

[Troubleshooting](troubleshooting.md) lists more log messages.

## Use OpenVoiceOS as the agent

The default agent plugin, `hivemind-ovos-agent-plugin`, connects to an OpenVoiceOS message bus at `127.0.0.1:8181`. It is the agent when `server.json` has no `agent_protocol` block. Start OpenVoiceOS first, then run `hivemind-core listen`. For another address, set `host` and `port` in `agent_protocol` (see [Configuration](configuration.md)). This agent does not need `hivemind-persona-agent-plugin` or `ovos-solver-failure-plugin`.

## Choose the listening address

Before you start the server, use `hivemind-core set-bind-host 10.2.0.1` to bind its
enabled HTTP and WebSocket listeners to a private address assigned to this
machine. For an existing server, restart it after changing the setting. See
[Bind to a private address](configuration.md#bind-to-a-private-address) for
container instructions and per-transport settings.

## Optional packages

| Extra or package | What it adds |
| :--- | :--- |
| `hivemind-core[presence]` | `hivemind-presence` and `hivemind-ggwave`: local network discovery (`presence` block) |
| `hivemind-http-protocol` | the HTTP transport `hivemind-http-plugin`, port 5679 by default |
| `hivemind-rendezvous` | the store-and-forward mailbox (`rendezvous` block) |

## Several servers on one machine

Each server needs its own `XDG_CONFIG_HOME` and `XDG_DATA_HOME`, because these hold the configuration, the client database and the node identity (`hivemind/hivemind-core/_identity.json`). Give each server a free port for each transport. The `agent_protocol` port selects the OpenVoiceOS instance that the server uses. When all transports stop, the log says `Every network protocol has stopped, this node no longer accepts clients`.

## Files

| Path | Contents |
| :--- | :--- |
| `~/.config/hivemind-core/server.json` | server configuration |
| `~/.local/share/hivemind-core/clients.db` | client database, SQLite backend |
| `~/.local/share/hivemind-core/clients.json` | client database, JSON backend |
| `~/.local/state/mycroft/hivemind.log` | log of `hivemind-core` commands and of `listen` |

The paths follow the XDG variables `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME`.

---
[Home](index.md) · [Clients →](clients.md)

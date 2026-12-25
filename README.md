# HiveMind-core
<!-- agent-hint
covers: what hivemind-core does, how to install it, one quickstart, links into docs/
source: pyproject.toml, hivemind_core/scripts.py
generated: no
verify: hivemind-core add-client --help >/dev/null 2>&1 && hivemind-core listen --help >/dev/null 2>&1 && for f in $(grep -o '(docs/[a-z0-9-]*\.md)' README.md | tr -d '()'); do test -f "$f" || exit 1; done
see: docs/index.md
-->

HiveMind-core is the server of a [HiveMind](https://github.com/JarbasHiveMind) network. Satellites, bridges and other servers connect to it. The server authenticates each connection with a Noise handshake, checks each message against a per-client whitelist and a policy chain, and passes the message to an agent such as [OpenVoiceOS](https://github.com/OpenVoiceOS). Plugins supply the transport, the agent, the binary handler and the client database.

## Install

Install the prerelease. The stable 4.0.0 does not start with `bitstring` 5 or later: each command fails with `ImportError: cannot import name 'BitStream'`.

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

## Quickstart

This quickstart uses the persona agent. It needs no account, no network service and no OpenVoiceOS. Its `ovos-solver-failure-plugin` is a test solver, and its answer shows that the full path works.

Set the agent. This command replaces an existing `server.json`:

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

Add a client, grant it the message types that it sends, and start the server. A new client is denied on each message until you run `allow-msg`. The `1` is the Node ID that `add-client` prints.

```bash
hivemind-core add-client --name kitchen
hivemind-core allow-msg ovos.utterance.handle recognizer_loop:utterance 1
hivemind-core listen
```

Open a second terminal in the same folder. Put the access key and the password that `add-client` printed in place of `ACCESS_KEY` and `PASSWORD`:

```bash
. .venv/bin/activate
hivemind-client --app kitchen set-identity --key ACCESS_KEY --password PASSWORD --host 127.0.0.1 --port 5678 --siteid kitchen
hivemind-client --app kitchen terminal
```

Type a question and press Enter. The solver answers each question with one of three fixed sentences: `404 brain not found`, `please install a brain before asking me questions` or `critical error, brain not available`. They are the test answers of this solver and no error of the server. The answer comes after the next prompt, for example:

```text
== connected to HiveMind
Utterance:what time is it
Utterance:>  critical error, brain not available
```

[Install and run a server](docs/install-and-run.md) explains each step, a client on a second machine, OpenVoiceOS as the agent, and what to do when a question gets no answer.

## Documentation

| Page | Contents |
| :--- | :--- |
| [Install and run a server](docs/install-and-run.md) | install, first client, start, files |
| [Add and manage clients](docs/clients.md) | the `hivemind-core` CLI |
| [Configuration reference](docs/configuration.md) | each key of `server.json` |
| [Security model](docs/security.md) | Noise handshake, key pin, rate limit, inbound gates |
| [Policies and ACLs](docs/policies.md) | whitelist and policy chain |
| [Plugins](docs/plugins.md) | network, agent, binary and database plugins |
| [Troubleshooting](docs/troubleshooting.md) | log messages and their fixes |
| [Contributing and tests](docs/contributing.md) | development setup and tests |

The [HiveMind community docs](https://jarbashivemind.github.io/HiveMind-community-docs/) describe the protocol, the satellites and the bridges. For support, join the [HiveMind Matrix chat](https://matrix.to/#/#jarbashivemind:matrix.org).

## Licence

HiveMind-core is under the [Apache License 2.0](LICENSE). Releases 3.4.1a4 to 4.2.0a1, the stable 4.0.0 included, were under AGPL-3.0. Each published release keeps the licence that it was published with. The HiveMind names and logos are trademarks and are not part of the licence: see [TRADEMARK-USAGE.md](TRADEMARK-USAGE.md). For sponsorship or paid support, write to [jarbasai@mailfence.com](mailto:jarbasai@mailfence.com).

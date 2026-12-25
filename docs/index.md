# HiveMind-core documentation
<!-- agent-hint
covers: the reading order of the docs and one line for each page
source: docs/
generated: no
verify: diff <(ls docs/*.md | grep -v index.md | xargs -n1 basename | sort) <(grep -o '([a-z0-9-]*\.md)' docs/index.md | tr -d '()' | sort -u)
see: ../README.md
-->

HiveMind-core is the server of a HiveMind network: it authenticates satellites with a Noise handshake, checks each message against a policy chain, and passes the messages to an agent such as OpenVoiceOS.

```mermaid
flowchart LR
    S1[satellite] -- Noise session --> N[network plugin]
    S2[bridge] -- Noise session --> N
    N --> G[inbound gates and policy chain]
    G --> A[agent plugin]
    A --> O[OpenVoiceOS or another agent]
    G --> B[binary plugin]
    D[(database plugin)] --- G
```

## Quickstart

Install a prerelease in a virtual environment, set an agent, add a client, start the server and ask a question with a text client. [Install and run a server](install-and-run.md) gives each command and its output.

## Pages

| Page | What you get there |
| :--- | :--- |
| [Install and run a server](install-and-run.md) | install, agent, first client, first answer, the files that the server writes |
| [Add and manage clients](clients.md) | the `hivemind-core` CLI: add, list, permissions, reset the Noise pin, remove |
| [Configuration reference](configuration.md) | each key of `server.json` with its default |
| [Security model](security.md) | access keys, the Noise handshake, the key pin, the rate limit, the inbound gates |
| [Policies and ACLs](policies.md) | the message type whitelist, the policy chain and the deny reply |
| [Plugins](plugins.md) | network, agent, binary and database plugins |
| [Troubleshooting](troubleshooting.md) | log messages and replies, with the cause and the fix |
| [Contributing and tests](contributing.md) | development setup, tests, CI and licence |

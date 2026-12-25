# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: open the
[Security tab](https://github.com/alexzanco/zai-core/security) of
this repository and choose "Report a vulnerability" (a private security
advisory). Do not open a public issue for a vulnerability.

Include the zai-core version, your host (distribution and kernel), and steps to
reproduce. Reports about the jail, the credential relay, the broker and the
commit path are the most useful.

## Supported versions

zai-core is pre-1.0. Only the latest 0.x release receives security fixes.

## Threat model in brief

zai-core treats the agent that writes documents as an untrusted contractor. It can
be wrong, and it can be steered by text it reads (prompt injection).

What the design guarantees:

- The author runs in a bubblewrap jail. It sees only the staged input files and
  one writable output directory. It cannot write the state store, and it cannot
  advance state: promotion, gates and commit run outside the jail.
- Gates decide from deterministic checks and rubric-driven judges. The judge is
  a fresh process with no tools that receives the document as inline data. The
  commit is a guarded transaction that evaluates the artifact again before it
  writes.
- With the credential relay, the jail holds no real model credential. A relay on
  the host adds the credential to Anthropic API requests. The jail holds a
  per-run secret that works nowhere else, and the relay refuses other hosts,
  paths and methods. The relay applies only to a run that is given `--credential`
  or has the `credential` key in its policy; the Archon plugin sends it once
  `zai-core setup` has been run.
- Network classes are explicit: `none`, `egress` (private network namespace, with
  nftables rules that block private, loopback and host addresses), `allowlist`
  (the same namespace, but only the hosts the policy names, on port 443, through a
  proxy outside the jail) and `host`, which needs a second opt-in
  (`allow_host_network`) because it exposes host loopback services and abstract
  unix sockets to the jail.
  Missing tooling is an error before launch, not a fallback to the host network.
- Fetching (`zai_core.fetch`, `zai_core.site`) connects only to public addresses,
  checked per connection, redirects and browser traffic included. The browser
  runs in Chromium's sandbox unless `ZAI_CORE_FETCH_CHROMIUM_SANDBOX=off` is set.
- Broker capabilities are named and typed. The broker accepts no shell
  commands, SQL or caller-chosen paths.

What it does not guarantee:

- A running step can spend your model quota through the relay.
- With `egress`, a step can send anything it can read to public hosts.
- With `allowlist`, a step can still send data to the hosts you list. The proxy
  checks the host name of a connection and does not look inside it. A listed host
  that stores data for anyone with an account, or that shares its servers with
  other sites, is a way out. A model API is such a host. List as few hosts as you
  can, and avoid wildcards on shared domains.
- Without the relay, a subscription setup token is passed into the jail, and a
  step can read it.
- The relay covers Anthropic only. A token file seeded into the jail for `agy`
  stays readable to the step. There is no relay for it: Google's Antigravity terms
  do not allow that login to be used by other software. Use `allowlist` to limit
  where a step could send it.
- There is no jail on macOS or Windows. The jail needs a Linux kernel with
  unprivileged user namespaces.
- A judge is a model. It lowers risk; it is not proof that a document is correct.
- Subscription mode is opt-in. Whether relaying your own subscription token is
  allowed by Anthropic's terms is not settled. Use an API key if you need
  certainty.

Details: [contracts/agent-execution-policy.md](contracts/agent-execution-policy.md)
and [ARCHITECTURE.md](ARCHITECTURE.md).

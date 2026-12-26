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

Only the latest release receives security fixes.

## Threat model in brief

zai-core treats the agent that writes documents as an untrusted contractor. It can
be wrong, and it can be steered by text it reads (prompt injection).

The points below hold for an author that runs through the zai-core supervisor
and for a commit that goes through `StageRuntime`. Code you run outside them,
including your checks, broker handlers and domain writes, is trusted code.

What the design guarantees:

- The author runs in a bubblewrap jail. It sees the system files under `/usr`,
  the staged input files, one writable output directory and the broker socket.
  Its only other writable places are its private HOME and a private `/tmp` and
  `/dev/shm`.
  With a network class other than `none` it also gets its capture root, which
  holds its private HOME, and the TLS and name resolution files it needs. It does
  not see your project, your state store or your home directory. It cannot
  advance state: gates and commit run outside the jail.
- Gates decide from deterministic checks and rubric-driven judges. A judge is a
  fresh process that receives the document as inline data. The `claude` judge
  has no tools. The `antigravity` judge can't switch its tools off and is refused
  unless the rubric sets `allowUnsafeJudge: true`.
- A commit reads the artifact once and writes only if a stored green verdict
  matches the hash of those bytes, the gate definition and the declared inputs,
  and no newer verdict for them is red or an error. It does not run the checks
  again.
- With the credential relay, the jail holds no real model credential. A relay on
  the host adds the credential to requests to the Anthropic API, and to no other
  host, path or method. The jail holds a per-run secret that works nowhere else.
  An author run uses the relay when it gets `--credential` or its policy has the
  `credential` key; the Archon plugin passes it when it is configured by
  `zai-core setup`. The `claude` judge uses the relay after `zai-core setup` too.
- A jail starts with an empty environment. The supervisor passes in only a short
  list of variables, by name.
- Files seeded into the author's HOME are there only while a run is in progress,
  but the author can make its own copy of anything it can read. A run that is
  killed with SIGKILL removes none of them.
- Network classes are explicit:
  - `none`: no network.
  - `egress`: a private network namespace. nftables rules refuse private,
    shared, link-local and loopback ranges and every address and connected
    network of the host. Public hosts are reachable.
  - `allowlist`: the same namespace, but the only way out is a proxy on the host
    that connects to the hosts the policy names, on port 443 (and the relay).
  - `host`: the host's network, including its loopback services and abstract
    unix sockets. It needs a second opt-in (`allow_host_network`).

  Missing tooling is an error before launch, never a fallback to the host
  network.
- Stopping a run ends every process of the jail. In the `egress` and `allowlist`
  classes a reaper process also ends them when the supervisor is killed.
- Fetching (`zai_core.fetch`, `zai_core.site`) connects only to public addresses,
  checked per connection, redirects and browser traffic included. The browser
  runs in Chromium's sandbox unless `ZAI_CORE_FETCH_CHROMIUM_SANDBOX=off` is set.
- The built-in broker capabilities take no shell command, SQL or host path. Every
  result that reaches the author is checked against a closed model. A capability
  you declare is as safe as its handler.

What it does not guarantee:

- A running step can spend your model quota through the relay.
- With `egress`, a step can send anything it can read to public hosts.
- With `allowlist`, a step can still send data to the hosts you list. The proxy
  checks the host name of a connection and does not look inside it. A listed host
  that stores data for anyone with an account, or that shares its servers with
  other sites, is a way out. A model API is such a host. List as few hosts as you
  can, and avoid wildcards on shared domains.
- A policy that grants `source.fetch` lets the step make the host request public
  URLs that the step chose. It can put data in them, whatever the network class.
- Without the relay, a subscription setup token is passed into the jail, and a
  step can read it. A step can also read every file you seed into the jail.
- The relay covers Anthropic only. A token file seeded into the jail for `agy`
  stays readable to the step. There is no relay for it: Google's Antigravity terms
  do not allow that login to be used by other software. Use `allowlist` to limit
  where a step could send it.
- Fetched documents are parsed as your user. The child process that converts
  binary files limits memory and time; it is not a sandbox.
- There is no jail on macOS or Windows. The jail needs a Linux kernel with
  unprivileged user namespaces.
- A judge is a model. It lowers risk; it is not proof that a document is correct.
- Subscription mode is opt-in. Whether relaying your own subscription token is
  allowed by Anthropic's terms is not settled. Use an API key if you need
  certainty.

Details: [contracts/agent-execution-policy.md](contracts/agent-execution-policy.md)
and [ARCHITECTURE.md](ARCHITECTURE.md).

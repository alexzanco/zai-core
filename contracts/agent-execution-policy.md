# Agent execution policy (zai-agent-execution-policy.v1)

`AgentExecutionPolicy` is the provider-neutral authority contract for an
untrusted author session. A policy names the exact staged input files, one
writable output directory, network class, capability names, and hard limits for
tool calls, individual and cumulative tool-result bytes, and wall time. Turn
and token limits belong to the engine adapter, not the process jail.
The jail sends EOF on stdin to noninteractive authors. When the supervisor runs
AGY in `--print` mode with a private capture root, it monitors a completed
`MODEL` / `PLANNER_RESPONSE` transcript row with nonempty content and no pending
tool calls. If the child remains alive beyond the 20 second default grace, the
supervisor reaps it and reports `AUTHOR_TURN_EXIT_STALLED`. The grace can be set
per call with `run_supervised(turn_exit_grace_s=...)`; it does not extend the wall
budget. A missing transcript leaves the wall budget in force.

The current local runner supports `network_class: none|egress|allowlist|host` and five
built-in capabilities (`source.fetch`, `source.get-slice`,
`gate.run-deterministic`, `gate.run`, `gate.report`; the keys of
`zai_core.sandbox.broker_results.BUILTIN_RESULTS`) plus capabilities the consumer
declares with typed argument contracts; anything else fails closed. The
provider names (`assets.candidates`, `socials.candidates`, `page.facts`,
`site.inspect`, `site.discover`) moved to consumer declarations in 0.2.0. An
unknown network class or capability, an `AgentExecutionPolicy` without a
limit, or a request/policy input mismatch is an error before the process
starts. A supervisor policy file may leave a limit out; it then gets the
documented default below, never an unlimited budget. It must never be downgraded to a warning or an
unrestricted process. Consumers declare additional capabilities with
`CapabilitySpec` when constructing the broker.

The jail process gets an explicit environment: `PATH`, the broker socket
path, and the policy's `runtime_env`, delivered as the process environment of
bwrap (and pasta), never on argv. Argv is world-readable in
`/proc/<pid>/cmdline`; a process environment is readable only by the same user.
Nothing else is inherited from the caller.

The broker is trusted code outside the jail and validates the run, stage
instance, external ID, source identity, slice limits, and aggregate budgets for
every capability request. It does not accept shell commands, SQL, or
caller-selected filesystem paths.

Results are bounded by shape as well as size. Every brokered capability has a
closed pydantic result model: the built-ins use `SourceFetchResult`,
`SourceSlice`, `GateFeedback` (gate runs) and `GateReportFeedback` (gate
reports) from `zai_core.sandbox`, and every `CapabilitySpec` must name its own
`result` model. A model must refuse unknown keys at every level; a free-form
mapping or untyped value is refused when the declaration is built. The broker
validates each handler result before budget accounting and delivers only what
the model accepted; a result that does not match is a `BrokerDenied` naming
field locations, never values. Gate handlers return `gate_feedback(report)` or
`report_feedback(stage_report)`, not the full verdict report. Only a
`source.fetch` result's `id` adds a source to the instance's readable set.

Under `network_class: host` (and, for public hosts, `egress`; for the listed
hosts, `allowlist`), the author holds
unrestricted outbound network, so broker mediation of `source.fetch` is
accounting, not confinement; the capability boundary is load-bearing only under
`network_class: none`.

## Supervisor policy file (`zai-core-sandbox run --policy`)

The JSON object a consumer writes for `zai-core-sandbox run` has exactly these
keys; any other key is refused before launch with an error naming it and the
allowed set (a misspelt budget would otherwise fall back to its default):

| Key | Required | Meaning |
|---|---|---|
| `run_id`, `stage`, `item_key`, `external_id`, `packet_type` | yes | Non-empty strings binding the session to one stage instance. |
| `packet` | yes | Path of the staged packet; `${RUN_ID}`, `${STAGE}`, `${ITEM}` are substituted. |
| `rw_output` | yes | The one writable output directory (same substitution). |
| `output_root` | no | Absolute folder `rw_output` must lie strictly below. Default: the packet's folder. |
| `capabilities` | yes | Non-empty list of capability names. |
| `packet_sha256` | no | `sha256:<hex>` the packet must match. |
| `net` | no | `false`/absent = `none`, `true` = `egress`, `{"allow": ["host", "*.domain"]}` = [`allowlist`](#named-hosts-only-posture-network_class-allowlist), or a class name (`none`, `egress`, `host`). |
| `allow_host_network` | no | Default `false`; `net: "host"` is refused without a literal `true`. |
| `engine` | no | `agy`, `claude` or `other`. `agy` turns on turn-stall detection for `--print` runs. A command named `agy` is refused without this key. |
| `fail_closed` | no | Default `true`; only a literal `false` relaxes it. |
| `credential` | no | `{"kind": "anthropic-api-key" \| "claude-setup-token", "path": "<host file>"}`: relay this host credential instead of passing it into the jail; see [Credential relay](#credential-relay). Needs `net: true` or an allowlist. `zai-core-sandbox run --credential KIND:PATH` supplies the same value. |
| `max_broker_calls` | no | Default 12. |
| `max_result_bytes` | no | Default 8192. |
| `max_cumulative_result_bytes` | no | Default 32768. |
| `max_wall_time_s` | no | Default 300. |

Both result budgets count the compact UTF-8 JSON the broker sends (0.12.0; before, non-ASCII characters counted as their `\uXXXX` escapes).

Budgets are positive integers; a boolean is refused (`true` is not a budget
of 1).

`run_id`, `stage` and `item_key` become parts of paths, so each must be one path
segment: no slash, backslash or control character, not `.` or `..`, at most 255
bytes.

An author's output path is never `/`, a system folder (`/boot`, `/dev`, `/etc`,
`/proc`, `/sys`, `/usr`), the home folder or one above it, a login or settings
folder in the home (`.ssh`, `.gnupg`, `.config`, `.aws`, `.claude`, `.gemini`,
the keyring), or the root of a git work tree.

`max_broker_calls` counts the author's calls to the broker, not the tool calls of
the author's own CLI. The old key `max_tool_calls` is refused.

A policy or capture root that is refused makes `zai-core-sandbox` print a
`SANDBOX_FAIL_CLOSED` status and exit 120. All exit codes are in
[PUBLIC-API.md](../PUBLIC-API.md#exit-codes).

Files seeded with `--seed-file` (and the copies agy makes of its login) are in
the capture root only while a run is in progress. The host remembers their
sources in the runtime folder, outside every jail, and copies them in again when
the root is reused. A run that is itself killed with SIGKILL removes none of them.

`rw_output` itself must not be a symlink. The supervisor keeps broker sockets in
`zai-core` under the user runtime directory, or in `/tmp/zai-core-<uid>` without
one, and refuses that folder unless it is a real directory owned by this user
with no group or other access.

## Run limits and teardown

Stopping a run (wall-clock budget, abort, turn stall, probe failure) kills every
process of the jail, not only pasta. The jail stays in the caller's process
group, so killing that group ends it too. An `egress` jail runs below a small
reaper process, so it also ends when pasta dies alone, only the supervisor is
killed, or the group gets a SIGTERM. The runner keeps the last 32 MiB of
each of stdout and stderr and marks a cut stream on its first line.

The jail's copies of the inputs and of the stdin file are in a
`zai-core-jail-*` folder in the host's temporary folder. A small janitor
process, in a session of its own, removes it when the supervisor is killed,
SIGKILL to the whole process group included. The folder stays when the janitor
is killed too (for example when a whole cgroup or container is killed, or by the
out-of-memory killer), or when the machine loses power. If the supervisor dies
in the instant before the janitor starts, an empty folder stays. A process that
the caller forked without `exec` during a run delays the removal until it exits.

## What the author can write

The output folder, the `runtime_rw_binds` (the capture root with the private
HOME), and two private scratch places that end with the run: `/tmp` and
`/dev/shm`. Devices such as `/dev/null` work. The rest of the jail is read-only,
`/`, `/etc`, `/dev` and `/workspace` included.

## Strict posture: `network_class: none`

The jail stages immutable input copies under `/workspace/inputs`, binds only
the declared output directory at `/workspace/output`, and does not mount the
project, canonical database, home, `.gemini`, or agent history. It unshares the
network. This is the strict filesystem-and-network confinement posture; missing
jail support is a typed failure before process launch.

## Outbound-only posture: `network_class: egress`

What `net: true` in a supervisor policy file means. The filesystem layout,
private HOME and credential channels are those of the host posture below; the
network differs. pasta (from passt) wraps bwrap in a private user and network
namespace with userspace NAT, and before bwrap starts an nftables table in that
namespace rejects every packet to:

- private, shared and link-local space: `10/8`, `100.64/10` (CGNAT, tailnets),
  `169.254/16`, `172.16/12`, `192.168/16`, `fc00::/7`, `fe80::/10`;
- loopback: `127/8`, `::1`;
- every address the host owns and every network it is connected to (docker
  bridges, VPN and tailnet interfaces, the LAN), read from `/proc` at launch.

pasta forwards nothing from namespace loopback to host loopback except UDP 53,
so the host stub resolver keeps working and no other host-loopback TCP or UDP
service answers. A resolver on a private address named in `/etc/resolv.conf`
stays reachable on port 53 only. The author runs in a nested user namespace and
cannot change the table. Missing pasta or nft is a `PolicyError` before launch,
never a fallback to the host namespace.

Judges use this posture too: `zai_core.judge` runs every judge jail, `claude`
and `antigravity` alike, with `network_class: egress`. A judge needs DNS and
HTTPS to its vendor's API and nothing on the host: `claude` talks to
`api.anthropic.com`, and agy authenticates from the token file seeded into its
private HOME and talks to Google's public endpoints, with no loopback auth
helper and no session bus.

Residual risk, by design: the author reaches **any public internet host**. An
author that holds its model credential directly (passed by env or seeded into
its HOME, the original behaviour) can send that credential, or anything else it
can read, to a server it chooses. A malicious or injected author can also fetch
from the public internet without the broker's budget or provenance. This
posture protects host and LAN services; it is not an exfiltration boundary. The
[credential relay](#credential-relay) removes the model credential from the
jail; what the author can read and send to public hosts is limited only by the
`allowlist` posture below. A public address that NATs back to the host (the host's
own public IP behind a router) is not detected either.

## Named-hosts-only posture: `network_class: allowlist`

What `"net": {"allow": ["api.example.com", "*.example.com"]}` means. The namespace
is built as for `egress`, with these differences:

- The nftables table drops every packet that is not on the namespace's own
  loopback, and pasta forwards no UDP. There is no `/etc/resolv.conf`. The author
  can't connect to any address or look up any name.
- The supervisor runs a proxy on host loopback for the length of the run. pasta
  forwards that one TCP port, and the jail environment names it in `HTTPS_PROXY`
  (loopback is excluded in `NO_PROXY`). A program that ignores `HTTPS_PROXY`
  reaches nothing. Claude Code and agy both honour it.
- The proxy accepts only `CONNECT <host>:443`. It compares the name with the list
  first; a name that is not listed is never looked up. It then resolves the name,
  refuses any answer that is not a public address, and connects to the address it
  checked. It does not decrypt the connection.
- Refused destinations are listed in the result as `refused_hosts` (at most 50).

An entry is a host name or `*.` and a domain of at least two labels. The wildcard
covers names below the domain, not the domain itself. IP addresses, ports, schemes
and `*.com` are refused. An empty list is accepted only with a credential relay:
the author then reaches the model API through the relay and nothing else.

Lists that were enough for a full turn on 2026-12-25 (vendors can change them;
`refused_hosts` shows what a run missed):

| CLI | `allow` |
|---|---|
| Claude Code, credential relay | `[]` |
| Claude Code, login passed into the jail | `["api.anthropic.com"]` |
| agy 1.6.3 | `["daily-cloudcode-pa.googleapis.com", "www.googleapis.com", "oauth2.googleapis.com"]` |

Residual risk: whatever a listed host accepts. The proxy sees the host name of a
connection, not its content, so it can't tell your account from another one at the
same vendor, and a name served by shared front-end servers may lead to other sites
on them. Judges do not use this posture yet.

## Credential relay

With a `credential` (policy key or `--credential`), the supervisor starts a
relay in its own process, on host loopback, before the jail and stops it in the
same `finally` that tears the broker down:

- The jail environment gets `ANTHROPIC_BASE_URL=http://127.0.0.1:<port>` and
  `ANTHROPIC_AUTH_TOKEN=<random per-run secret>`, through the process
  environment, never argv. No real credential exists in the jail: a policy that
  also passes `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_API_KEY` or
  `CLAUDE_API_KEY` (by `--pass-env` or `runtime_env`) is refused.
- pasta forwards exactly that one TCP port from namespace loopback to host
  loopback (`-T <port>` instead of `-T none`). Namespace loopback traffic never
  crosses the egress filter, which is unchanged. Any other host process that
  finds the port still needs the per-run secret.
- The relay accepts only requests that present the secret (as
  `Authorization: Bearer` or `x-api-key`, constant-time compare), only
  `POST /v1/messages`, `POST /v1/messages/count_tokens` and `GET /v1/models`
  (with an optional model id), refuses everything else with 403 (CONNECT
  included), caps the request body (32 MiB, `Content-Length` required), forwards
  an allowlist of headers to the fixed upstream `https://api.anthropic.com`
  (TLS verified, no proxy variables, redirects never followed), swaps in the real
  credential (`x-api-key` for an API key; `Authorization: Bearer` plus the OAuth
  `anthropic-beta` value for a setup token), streams the response unbuffered and
  never logs a secret.
- The credential file must be a regular, non-symlink file owned by the caller,
  mode 0600, with one token on one line. `net: none` and `net: host` with a
  credential are errors: `none` could not reach the relay and `host` shares the
  host network, which defeats the point. Failure is a `PolicyError` before the
  jail starts.
- Residual: during its run a step can still spend the credential's quota
  through the relay.

Judges use the same relay (`AdapterPrereqs.credential`) when `zai-core setup` has
selected one. `auth: claude-setup-token` (subscription through the relay) is an
explicit, opt-in choice; see `README.md`.

## Filesystem-only host-network posture: `network_class: host`

No built-in caller uses this class any more: supervisor policies must name it
outright (`net: host`), and judges run in `egress`.

An `egress` or `host` jail gets a generated `/etc/resolv.conf` with
only the host's `nameserver` and `options` lines, so it does not learn the
host's search domain, and a generated `/etc/hosts` with loopback names only.

`host` shares the host's network namespace. The jail can connect to every
service on host loopback, and to every abstract unix socket, which the
filesystem isolation does not cover: X11 (guarded only by its cookie), D-Bus and
systemd peers, desktop agents. It therefore needs `allow_host_network`.

The same project/database isolation and staged-input/output layout apply, but a
full agent runtime needs outbound network access. Each invocation receives a
fresh private HOME/XDG state directory; host `.gemini`, brain, history, scratch,
memory, worktrees, and keyring files are forbidden mounts. The runner exposes
outbound network and the credentials the caller seeds (`--seed-file`) or passes
by allowlisted name (`--pass-env`); no D-Bus session bus is bound, because it
would expose the desktop keyring and every session service. This posture does **not** prevent credential abuse or
network exfiltration, but native file and shell tools share the same bwrap
namespace and cannot discover the omitted host trees. It remains fail-closed if
the declared jail cannot start.

# zai-core

A Python library for gated agentic workflows: an agent writes a document, and only checks and a judge decide whether it is committed.

## Why

Treat the agent as an untrusted contractor. It writes documents. It never
advances state.

- The author runs in a jail with the files it needs and one place to write.
- Deterministic checks and an LLM judge with a rubric decide pass or fail.
- Only trusted code, outside the jail, commits. The commit is guarded and idempotent.
- The jail holds no real model credential when you use the credential relay.

## How a run flows

```text
  stage              author (jailed)          gate                    commit
  -----              ---------------          ----                    ------
  write packet  -->  read packet,        -->  deterministic checks -->  guarded write
  and jail policy    write note.md             + rubric judge           to your database
                          ^                         |
                          +---- reasons if red -----+   (revision loop)
```

Only the author step is jailed. Stage, gate and commit are your code and zai-core
running on the host.

## Quickstart

On Linux, with the [host requirements](#requirements), uv, Claude Code, Archon
and the Archon plugin in place:

```bash
git clone https://github.com/alexzanco/zai-core.git
cd zai-core/examples/hello-note
uv sync
uv run zai-core setup --supervisor "$PWD/hello-sandbox"
archon project add --path . --folder --name hello-note
archon workflow run --workflow hello-note --project hello-note --no-worktree --message "first run"
```

The last command makes paid model calls. [docs/quickstart.md](docs/quickstart.md)
covers every step, including installing the plugin, what you should see, and
troubleshooting.

## How it fits together

- **zai-core** (this repository) is the library. It owns the stage state machine
  (`StageRuntime`: evaluate, commit, report), gates, judges and rubrics, the
  bubblewrap jail and its supervisor, the credential relay, provenance, and
  `zai-core setup`.
- **[Archon](https://github.com/coleam00/Archon)** is the workflow engine. Your
  workflow is YAML: bash nodes call your code, an agent node runs the author.
- **[archon-jailed-providers](https://github.com/alexzanco/archon-jailed-providers)**
  is the Archon plugin that runs `claude` or `agy` inside the zai-core jail.
- **[zcap](https://github.com/alexzanco/zcap)** is optional:
  agent-native CLIs for mail, calendars, tasks and messaging
  (`zcap install <tool>`). zai-core also depends on its `zcap-python` library.

Your own code, a "consumer project", holds the domain database, the stage
functions and the rubrics. See [examples/hello-note](examples/hello-note) for
the smallest one.

## Install

The PyPI package is `zai-core-python`: a light core plus extras:

```bash
pip install zai-core-python            # core: state machine, gates, judges, jail
pip install 'zai-core-python[fetch]'   # + zai_core.fetch, zai_core.site, zfetch (Playwright, markitdown, ...)
pip install 'zai-core-python[fetch,sandbox]'   # everything a consumer of 0.8 had
```

`sandbox` adds no Python package (the jail needs only the system tools below);
it is declared so the spec stays stable. Importing `zai_core.fetch` without the
`fetch` extra raises an `ImportError` that names the fix. After installing
`fetch`, run `playwright install chromium` for the render fallback.
See [PUBLIC-API.md](PUBLIC-API.md#install-and-extras-090).

### Browser sandbox

The render fallback opens pages from the internet, so Chromium runs with its own
sandbox. Where the host does not allow that, a render fails with
`browser-sandbox-unavailable`. Ubuntu 23.10 and later block it for the Chromium
that Playwright installs. To allow it, save this as
`/etc/apparmor.d/playwright-chromium` and run
`sudo apparmor_parser -r /etc/apparmor.d/playwright-chromium`:

```text
abi <abi/4.0>,
include <tunables/global>

profile playwright-chromium @{HOME}/.cache/ms-playwright/chromium*/*/{chrome,chrome-headless-shell} flags=(unconfined) {
  userns,
}
```

It lets any program at that path create user namespaces, and your user can write
there. In a container, or as root, Chromium's sandbox usually cannot start at all.
`ZAI_CORE_FETCH_CHROMIUM_SANDBOX=off` renders without it: a browser bug could then
give a hostile page your user's access, so use it only for sites you trust or
inside another sandbox.

## Requirements

The library imports anywhere Python 3.12+ runs. Python 3.12 to 3.14 are
tested; 3.15 does not work yet with the `[fetch]` extra. The author jail and the jailed
judge need a Linux host with unprivileged user namespaces. There is no macOS or
Windows jail.

| Need | Why | Debian/Ubuntu |
|---|---|---|
| Linux kernel with user namespaces | bwrap creates an unprivileged user, mount and PID namespace per session | none |
| bubblewrap at `/usr/bin/bwrap` | the jail; the path is fixed because Ubuntu's AppArmor profile attaches to it by path (a copy elsewhere fails with `setting up uid map: Permission denied`) | `apt install bubblewrap` |
| passt (`pasta`) on `PATH` or in `ZAI_CORE_PASTA_BIN` | the `egress` network class: a private network namespace with userspace NAT | `apt install passt` |
| nftables (`nft` on `PATH`, `/usr/sbin` or `ZAI_CORE_NFT_BIN`) | an `egress` jail installs a ruleset that blocks private, loopback and host addresses before the author starts | `apt install nftables` |
| [uv](https://docs.astral.sh/uv/) | installs and runs zai-core | see the uv docs |
| Archon 0.20.0 or later, plus the `archon-jailed-providers` plugin | runs the workflow | [docs/quickstart.md](docs/quickstart.md) |
| `claude` CLI, logged in | the judge and the example author | [Claude Code](https://claude.ai/code) |

Missing pasta or nft is an error before launch, never a fallback to the host
network. `network_class: none` needs only bubblewrap. A judge on
`provider: antigravity` needs `agy` instead of `claude`.

**Ubuntu and AppArmor.** Ubuntu sets `kernel.apparmor_restrict_unprivileged_userns=1`,
so bwrap gets a user namespace only through an AppArmor profile that names it.

- Ubuntu 25.10 and later load `/etc/apparmor.d/bwrap-userns-restrict` from the
  `apparmor` package. Nothing to do.
- Ubuntu 24.04 LTS ships that profile only in `/usr/share/apparmor/extra-profiles/`
  (package `apparmor-profiles`), not loaded. Either step needs root:
  - load the profile:
    `sudo apt install apparmor-profiles && sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/ && sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict`
  - or lift the restriction for every program (what CI does):
    `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`
    (persist it in `/etc/sysctl.d/` if you choose this)

Check a host with `/usr/bin/bwrap --unshare-user --ro-bind / / true && echo ok`.

## Credentials

`zai-core setup` stores one model credential, mode 0600, under `~/.config/zai-core/`,
and adds `assistants.claude-cli` to `~/.archon/config.yaml` after showing you the
diff. With `--supervisor PATH` it also sets `supervisorBin` to your supervisor
executable. The plugin runs only a supervisor your config trusts, and
`zai-core-sandbox` alone refuses every run because it has no broker:
[docs/jailed-node.md](docs/jailed-node.md).

- **API key (default, recommended).** An Anthropic API key.
- **Subscription relay (opt-in).** A `claude setup-token` token. `zai-core setup`
  asks for an explicit choice and acknowledgement.

**What the relay protects.** A small relay on your machine adds the credential to
requests for the Anthropic API only. The jail holds a per-run secret that works
nowhere else, so a prompt-injected step cannot read or steal your credential.

**What it does not protect.** While a step runs it can spend your quota through
the relay. It can also send anything it can read to public hosts under the
`egress` class; a policy with `"net": {"allow": ["host", ...]}` limits it to the
hosts you name. A setup
that skips `zai-core setup` keeps the older behavior, where the setup token enters
the jail. `agy` (Google login) is unchanged.

**Subscription mode is opt-in and unsettled.** Anthropic's Claude Code legal page
does not permit third-party developers to "route requests through Free, Pro,
Max, or Ultra plan credentials on behalf of their users" or to "collect, store,
or intermediate Claude.ai credentials". It allows an end user to sign in to the
unmodified Claude Code binary with their own subscription. Whether a local relay
for your own token is on the allowed side is not settled. The API key is the
default, and the subscription relay needs an explicit choice.

## Personal data

If your documents contain personal data, you decide why and how it is processed:
you, the operator, are the controller. Stage only what the task needs. Whatever a
step or a judge reads is sent to the model provider you configured. zai-core
keeps verdicts, reports and judge output on your disk and does not delete them,
so set and enforce your own retention period. This is not legal advice.

## Documentation

- [docs/quickstart.md](docs/quickstart.md): zero to a first gated run
- [docs/jailed-node.md](docs/jailed-node.md): from the library to a jailed Archon node: the packet, your supervisor, the workflow
- [docs/operations.md](docs/operations.md): logs, failed runs, resuming, backups, quota
- [examples/hello-note](examples/hello-note): the smallest working consumer
- [PLAYBOOK.md](PLAYBOOK.md): principles, the gated-stage pattern, revision loop, judges, rubrics, build checklist
- [PUBLIC-API.md](PUBLIC-API.md): the supported Python interface
- [ARCHITECTURE.md](ARCHITECTURE.md): dependencies and trust boundaries
- [CONTEXT.md](CONTEXT.md): shared vocabulary
- [CHANGELOG.md](CHANGELOG.md): what changed when
- [contracts/](contracts/): the schemas and interface contracts (verdict, rubric, stage state, execution policy, fetch receipt, CLI and skill contracts)
- [SECURITY.md](SECURITY.md) and [CONTRIBUTING.md](CONTRIBUTING.md)

## Status

Pre-1.0. The API can change between 0.x releases; breaking changes are listed
in [CHANGELOG.md](CHANGELOG.md). The library alone installs with
`pip install zai-core-python` (or `uv add zai-core-python`); the quickstart clones the repository
because it runs the example.

## License

MIT. See [LICENSE](LICENSE).

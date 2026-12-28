# zai-core

A Python library that keeps a draft only if it passes your checks.

A script or a model writes a draft. Your checks look at it, and a judge can look
at it too. A draft that does not pass goes back with the reasons. Only the exact
bytes that passed are saved. Run the script again and it picks up where it
stopped.

The same library also holds the parts for [a jailed Archon
workflow](#the-jailed-archon-workflow), where an agent writes and trusted code
commits.

## Run, check and save (experimental)

This part is experimental: it may change in a minor release. It needs Python 3.12
or later and nothing else, on Linux or macOS. It is tested on Linux.

```bash
pip install zai-core-python
```

Save this as `lamp.py`:

<!-- example: lamp.py -->
```python
import zai_core as zc

NOTICE = "The Heron lamp costs 34.50 euro. It ships on Monday."


def write(attempt: zc.Attempt) -> str:
    # Stands in for a model. Its first price is wrong.
    print(f"round {attempt.round}, problems so far: {attempt.feedback or 'none'}")
    price = "34.50" if "NUMBER_NOT_IN_SOURCE" in attempt.feedback else "35"
    return f"Heron lamp: {price} euro, ships on Monday.\n"


def judge(draft: zc.Draft) -> zc.Verdict:
    # Stands in for a model that reads the draft.
    if "Monday" in draft.text:
        return zc.Verdict(True)
    return zc.Verdict(False, ["the shipping day is missing"])


judge.identity = "shipping-day-1"

result = zc.run(
    write,
    key="heron-lamp",
    inputs={"notice": NOTICE},
    checks=[zc.checks.numbers_in("notice")],
    judge=judge,
    save_to="out/heron.txt",
    store="gate.db",
)
print(result)
```

`python lamp.py` prints:

<!-- output: first run -->
```text
round 1, problems so far: none
round 2, problems so far: NUMBER_NOT_IN_SOURCE: 35 is not in input "notice"
passed in round 2 of 3, saved out/heron.txt (sha256:2b81c65b3900534024be57d3b77baef9830e755b1f9fc909e4a5dcbb503be698)
```

The first draft has a price that is not in the notice, so it is not saved. The
second draft passes, and `out/heron.txt` holds exactly those bytes.

Run `python lamp.py` again:

<!-- output: second run -->
```text
passed in round 2 of 3, saved out/heron.txt (sha256:2b81c65b3900534024be57d3b77baef9830e755b1f9fc909e4a5dcbb503be698)
```

The job is finished, so the producer is not asked and the file is not written
again. A job is named by its `key` and its `inputs`: change the notice and it is
a new job. Every draft is kept in `gate.db`.

### A model as the producer

A producer is any function from an `Attempt` to `str` or `bytes`.
`zc.command(argv)` makes one from a command that reads the prompt on stdin and
writes its answer to stdout, such as a model's command line. See
[examples/extract-price](examples/extract-price/extract.py).

The command runs as your user, with your files. On Linux, give it a jail:

```python
ask = zc.command(
    ["/usr/bin/python3", "/workspace/inputs/write.py"],
    jail=zc.Jail(inputs=["write.py", "notice.txt"]),
)
```

In the jail it reads `/usr` and the named files, writes to one temporary folder,
and has no network unless you name hosts. It needs
[bubblewrap](#requirements). If the jail cannot start, the command does not run.

### A judge

A judge is a function from a `Draft` to a `Verdict`, with an `identity` string.
It runs only when every check passed. A new `identity` judges drafts again. With
`judge=zc.human`, the job waits until a person calls `zc.approve` or
`zc.reject`. See [examples/quoted-summary](examples/quoted-summary/summary.py).

`zc.claude_judge` is a ready-made judge. It asks your installed `claude`, with
the login it has, and each call uses your quota:

```python
judge = zc.claude_judge(
    "Fail a text that states anything the notice does not.",
    model="claude-haiku-5-5",
    inputs=["notice"],
)
```

It sees the draft and only the inputs you name, and `claude` gets no tools. If
there is no clear verdict, the result is `error`, never `passed`.

### What the result says

`zc.run` returns a result. A rejection is a result, not an exception.

| `result.status` | Meaning | Saved |
|---|---|---|
| `passed` | the draft passed every check and the judge | yes, if there is a `save_to` |
| `rejected` | a check, the judge or a person said no, and no round is left | no |
| `error` | something could not run or be read; `result.reasons` says what | no, except after `SAVE_FAILED` |
| `waiting` | the judge left the decision for later | no |
| `conflict` | the destination is not what the job first saw | no |

`SAVE_FAILED` means the save was not recorded. The file may already hold the
passed bytes, or your callback may already have run. Run the script again.

### How sure the save is

| `save_to` | Guarantee |
|---|---|
| a path or `FileTarget(path)` | atomic replace, finished by a rerun after a crash: effectively once |
| `SqliteTarget(store, write)` | your write and the receipt are one transaction: exactly once. The database is the store |
| `CallbackTarget(write)` | called at least once. It must be idempotent on the hash and do its own compare-and-swap |

[PUBLIC-API.md](PUBLIC-API.md#run-check-and-save-experimental) has the limits of
each, and the ready-made checks.

### What it does not protect against

- Without a jail it protects against mistakes, not against a hostile agent. A
  producer with a shell can edit the store, the checks or the saved file. Keep
  `store` and `save_to` outside the folder it works in. To hold a hostile agent,
  give `zc.command` a `jail`, or use [the jailed
  workflow](#the-jailed-archon-workflow). Your checks and the judge always run
  outside the jail.
- A check shows only what it checks. `numbers_in` shows that a number occurs in
  the input, not that it is the right one.
- A call to the producer or the judge that is interrupted before it returns is
  made again.
- The store holds every draft, so it may hold personal data. Nothing expires.

## From a workflow engine

[docs/engines.md](docs/engines.md) shows two ways, each with complete files:

- **Archon** runs the loop. A step calls `zc.check` on each draft.
- **Kestra** runs the script. The script calls `zc.run`, which runs the loop.

## The jailed Archon workflow

This is the stronger setup: the author is an agent in a jail, and it cannot
commit anything itself. It needs Linux and more tools.

### Why

Treat the agent as an untrusted contractor. It writes documents. It never
advances state.

- The author runs in a jail with the files it needs and one place to write.
- Deterministic checks and an LLM judge with a rubric decide pass or fail.
- Only trusted code, outside the jail, commits. The commit is guarded and idempotent.
- The jail holds no real model credential when you use the credential relay.

### How a run flows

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

This is a first run of the jailed workflow. On Linux, with the [host requirements](#requirements), uv, Claude Code, Archon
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
pip install zai-core-python            # core: run and check, state machine, gates, judges, jail
pip install 'zai-core-python[fetch]'   # + zai_core.fetch, zai_core.site, zfetch (Playwright, markitdown, ...)
pip install 'zai-core-python[fetch,sandbox]'   # everything a consumer of 0.8 had
```

`sandbox` adds no Python package (the jail needs only the system tools below);
it is declared so the spec stays stable. Importing `zai_core.fetch` without the
`fetch` extra raises an `ImportError` that names the fix. After installing
`fetch`, run `playwright install chromium` for the render fallback.
See [PUBLIC-API.md](PUBLIC-API.md#install-and-extras).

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
executable, a few lines around `supervisor_main`. The plugin runs only a
supervisor your config trusts: [docs/jailed-node.md](docs/jailed-node.md).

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

- [docs/engines.md](docs/engines.md): `zc.run` and `zc.check` from Archon and from Kestra
- [docs/quickstart.md](docs/quickstart.md): zero to a first gated run of the jailed workflow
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

Stable since 1.0: what [PUBLIC-API.md](PUBLIC-API.md) lists as stable breaks only
in a new major version. `zc.run`, `zc.check`, the ready-made judge and the other
parts marked experimental may still change in a minor release. Every change is in
[CHANGELOG.md](CHANGELOG.md). The library alone installs with
`pip install zai-core-python` (or `uv add zai-core-python`); the quickstart clones the repository
because it runs the example.

## License

MIT. See [LICENSE](LICENSE).

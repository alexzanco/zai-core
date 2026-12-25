# Quickstart

From a clean Linux machine to a first gated run, in about ten steps. The run
uses the [hello-note example](../examples/hello-note): a jailed Claude author
writes a three-sentence note, a check and a judge gate it, and a guarded commit
stores it. It makes a few small model calls, which cost money on an API key.

## 1. Check the host

You need Linux with unprivileged user namespaces. Install the jail tools:

```bash
sudo apt install bubblewrap passt nftables
```

bubblewrap must be at `/usr/bin/bwrap`. Then check that it can create a user
namespace:

```bash
/usr/bin/bwrap --unshare-user --ro-bind / / true && echo ok
```

On **Ubuntu 24.04 LTS** this fails with `setting up uid map: Permission denied`
until you load the AppArmor profile (Ubuntu 25.10 and later need nothing):

```bash
sudo apt install apparmor-profiles
sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

The alternative lifts the restriction for every program:
`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`.

`zai-core setup` (step 6) repeats these checks and prints a fix for each failure.

## 2. Install uv and Claude Code

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Install
[Claude Code](https://claude.ai/code) and sign in once by running `claude`. The
judge uses that login on the host.

## 3. Install Archon

[Archon](https://github.com/coleam00/Archon) runs the workflow. You need
Archon 0.20.0 or later: the jailed provider plugin speaks provider plugin
protocol 8, which 0.20.0 introduced. Follow the
[Archon installation guide](https://archon.diy/getting-started/installation/),
then check:

```bash
archon version
```

An older Archon refuses the plugin when it connects, because the protocols differ.

## 4. Install the Archon plugin

```bash
archon plugin add alexzanco/archon-jailed-providers/plugins/provider-claude-cli
```

(`provider-agy` is the same for Google Antigravity; the example does not need
it.)

## 5. Get zai-core

Clone the repository; it holds the example you will run:

```bash
git clone https://github.com/alexzanco/zai-core.git
cd zai-core
uv sync
```

To use the library in your own project instead, `uv add zai-core-python` (or
`pip install zai-core-python`) is enough. The PyPI name has `-python` because `zaicore` belongs to an unrelated project; the import is `zai_core`.

## 6. Run `zai-core setup`

```bash
uv run zai-core setup
```

It checks bubblewrap, pasta, nftables and user namespaces, asks for an
Anthropic API key (recommended) or, opt-in, a Claude subscription setup token,
stores it mode 0600 under `~/.config/zai-core/`, shows the diff, and adds
`assistants.claude-cli` to `~/.archon/config.yaml`. In a script:

```bash
uv run zai-core setup --non-interactive --auth api-key --api-key-file KEYFILE --yes
```

Read the subscription note in the [README](../README.md#credentials) before you
choose the subscription option.

## 7. Register the example

```bash
uv sync --project examples/hello-note
archon project add --path examples/hello-note --folder --name hello-note
```

The first command installs the example's dependencies now, so the workflow does
not wait for them. The example runs against the zai-core checkout it lives in.

## 8. Run it

```bash
archon workflow run --workflow hello-note --project hello-note --no-worktree \
  --message "first run"
```

Archon follows the run until it ends and exits 0 on success. Set `HELLO_TOPIC`
in the environment of the `archon` command to change the topic, and
`HELLO_NET` (`none`, `egress`, `host`) to change the author's network class. The
author needs `egress` to reach the model API.

## What you should see

The workflow has these nodes:

| Node | What happens |
|---|---|
| `stage` | `hello.py stage` writes a packet and a jail policy under `work/<run>/stage/`. |
| `jail` | `jail.py publish` copies the policy where the plugin looks for it. |
| `note` / `write` | The author runs in the jail, reads `/workspace/inputs/packet.json`, writes `note.md`, and may call `stage run-gate` for feedback. |
| `note` / `gate` | `hello.py promote` copies `note.md` out of the jail, then `hello.py gate` runs the sentence-count check and the judge. A red verdict sends the reasons back to the author, for at most 2 iterations. |
| `commit` | `hello.py commit` evaluates again and writes the note to the database. |
| `cleanup` | Removes the published jail files. It runs even after a failure. |

The committed note is in `examples/hello-note/data/hello.sqlite`. With the
`sqlite3` command (`sudo apt install sqlite3`):

```bash
sqlite3 examples/hello-note/data/hello.sqlite "select run_id, body from notes"
sqlite3 examples/hello-note/data/hello.sqlite ".tables"
```

`notes` is the example's own table. The `zai_*` tables beside it hold the
framework's state: evaluations, verdicts and the commit record for each run.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `bwrap: setting up uid map: Permission denied` | Ubuntu's AppArmor restriction. Load the profile or lift the sysctl, step 1. Also check that bwrap is `/usr/bin/bwrap`, not a copy elsewhere. |
| `PolicyError` naming `pasta` or `nft` before launch | Install `passt` or `nftables`, or point `ZAI_CORE_PASTA_BIN` or `ZAI_CORE_NFT_BIN` at the binary. zai-core never falls back to the host network. |
| The gate reports an error from the judge, or the judge prints a login prompt | `claude` on the host is not signed in. Run `claude`, sign in, and rerun. The run stops on a judge error instead of looping. |
| The author cannot reach the model | `HELLO_NET` is `none`. Unset it or set `egress`. (Expected from the network classes; not exercised in this guide.) |
| `credential flag must be KIND:PATH`, or the supervisor rejects `--credential` | The supervisor received a malformed flag or is an older zai-core without the relay. The flag is `KIND:PATH`. Use zai-core 0.8.0 or later in the environment that runs your supervisor. A node's `supervisor_bin` must be your own supervisor executable (see [the example](../examples/hello-note/supervisor.py)); `zai-core-sandbox` alone refuses every run because it has no broker factory, so `zai-core setup` does not write `supervisorBin`: set it in the plugin config, or `supervisor_bin` on the node, to your own. |
| Archon refuses the plugin at connect | Archon is older than 0.20.0. Upgrade it, step 3. |
| `WORKFLOW_ID is missing` or `XDG_RUNTIME_DIR is not an absolute dir` from `jail.py` | You ran `jail.py` by hand. It reads both from the environment Archon provides. |

## Build your own stage

The example is one stage. To build yours:

1. Read the [PLAYBOOK.md](../PLAYBOOK.md): the gated-stage pattern, the revision
   loop, judges, rubrics, and the build checklist.
2. Use only the supported imports in [PUBLIC-API.md](../PUBLIC-API.md).
3. Copy `examples/hello-note` and change `hello.py` (the packet, the checks, the
   domain write), the rubric, and the author prompt.
4. Keep the contracts in [contracts/](../contracts/) open while you work: the
   rubric schema and the execution policy are the two you will touch first.

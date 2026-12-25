# Quickstart
<!-- CI runs the bash blocks marked `ci`, in order, from the built wheel with a stub
     `claude` (scripts/quickstart_ci.sh). Mark every new bash block `ci` or `not-ci`. -->

From a clean Linux machine to a first gated run, in about ten steps. The run
uses the [hello-note example](../examples/hello-note): a jailed Claude author
writes a three-sentence note, a check and a judge gate it, and a guarded commit
stores it. It makes a few small model calls, which cost money on an API key.

The example supplies the one piece zai-core does not ship: a supervisor, the
program that builds the jail and answers the author's requests. How to write your
own is in [jailed-node.md](jailed-node.md).

## 1. Check the host

You need Linux with unprivileged user namespaces. Install the jail tools:

<!-- not-ci: CI installs the same packages in its own setup step -->
```bash
sudo apt install bubblewrap passt nftables git sqlite3
```

bubblewrap must be at `/usr/bin/bwrap`. Then check that it can create a user
namespace:

<!-- ci -->
```bash
/usr/bin/bwrap --unshare-user --ro-bind / / true && echo ok
```

On **Ubuntu 24.04 LTS** this fails with `setting up uid map: Permission denied`
until you load the AppArmor profile (Ubuntu 25.10 and later need nothing):

<!-- not-ci: only Ubuntu 24.04, needs a change to the host -->
```bash
sudo apt install apparmor-profiles
sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

The alternative lifts the restriction for every program:
`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`.

`zai-core setup` (step 6) repeats these checks and prints a fix for each failure.

`XDG_RUNTIME_DIR` must name your private runtime folder. A desktop or SSH login
sets it. A container, `su` or a cron job may not: then set it to a folder only you
can read (`mkdir -m 700`).

## 2. Install uv and Claude Code

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Claude Code](https://claude.ai/code). You do not need to sign in to Claude Code:
the author and the judge both use the credential you give `zai-core setup`.
`claude` must be on the `PATH` of the shell that runs Archon.

## 3. Install Archon

[Archon](https://github.com/coleam00/Archon) runs the workflow. You need
Archon 0.20.0 or later: the jailed provider plugin speaks provider plugin
protocol 8, which 0.20.0 introduced. Follow the
[Archon installation guide](https://archon.diy/getting-started/installation/),
then check:

<!-- ci -->
```bash
archon version
```

An older Archon refuses the plugin when it connects, because the protocols differ.

## 4. Install the Archon plugin

<!-- ci -->
```bash
archon plugin add alexzanco/archon-jailed-providers/plugins/provider-claude-cli
```

(`provider-agy` is the same for Google Antigravity; the example does not need
it.)

## 5. Get the example

The example is in the zai-core repository. Clone it and stay in the example's
folder for the rest of this guide:

<!-- not-ci: CI copies the example folder and installs the built wheel instead -->
```bash
git clone https://github.com/alexzanco/zai-core.git
cd zai-core/examples/hello-note
```

<!-- ci -->
```bash
uv sync
```

This installs zai-core from the clone into the example's own environment. To use
the library in your own project instead, `uv add zai-core-python` (or
`pip install zai-core-python`) is enough. The PyPI name has `-python` because
`zaicore` belongs to an unrelated project; the import is `zai_core`.

## 6. Run `zai-core setup`

<!-- not-ci: asks questions; CI runs the scripted form below -->
```bash
uv run zai-core setup --supervisor "$PWD/hello-sandbox"
```

It checks bubblewrap, pasta, nftables and user namespaces, asks for an
Anthropic API key (recommended) or, opt-in, a Claude subscription setup token,
stores it mode 0600 under `~/.config/zai-core/`, shows the diff, and adds
`assistants.claude-cli` to `~/.archon/config.yaml`. In a script, with your key in
a file only you can read, named by `KEYFILE`:

<!-- ci -->
```bash
uv run zai-core setup --non-interactive --auth api-key --api-key-file "$KEYFILE" \
  --yes --supervisor "$PWD/hello-sandbox"
```

Read the subscription note in the [README](../README.md#credentials) before you
choose the subscription option.

**Why `--supervisor`.** The supervisor is what confines the author, and a
workflow file names it. So the plugin runs only a supervisor that *your* config
trusts. `--supervisor` writes it as `supervisorBin`. If you already have an
`assistants.claude-cli` block, setup does not edit it: add the lines it prints
yourself. If that block already names another `supervisorBin`, add this folder to
`supervisorPaths` instead:

```yaml
assistants:
  claude-cli:
    supervisorPaths:
      - /absolute/path/to/zai-core/examples/hello-note
```

## 7. Register the example

<!-- ci -->
```bash
archon project add --path . --folder --name hello-note
```

## 8. Run it

<!-- ci -->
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

The committed note is in `data/hello.sqlite`. With the `sqlite3` command:

<!-- ci -->
```bash
sqlite3 data/hello.sqlite "select run_id, body from notes"
sqlite3 data/hello.sqlite ".tables"
```

`notes` is the example's own table. The `zai_*` tables beside it hold the
framework's state: evaluations, verdicts and the commit record for each run.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `bwrap: setting up uid map: Permission denied` | Ubuntu's AppArmor restriction. Load the profile or lift the sysctl, step 1. Also check that bwrap is `/usr/bin/bwrap`, not a copy elsewhere. |
| `PolicyError` naming `pasta` or `nft` before launch | Install `passt` or `nftables`, or point `ZAI_CORE_PASTA_BIN` or `ZAI_CORE_NFT_BIN` at the binary. zai-core never falls back to the host network. |
| The gate stops with `JUDGE_ENGINE_UNAUTHENTICATED` | The judge's credential was refused or is missing. Run `zai-core setup` again. The run stops on a judge error instead of looping. |
| The gate stops with `JUDGE_QUOTA_EXHAUSTED` | Your plan or key is out of quota. Wait, then resume the run: [operations.md](operations.md#resume-a-run). |
| `supervisor ... is not trusted` | The plugin config names no supervisor, or another one. See step 6. |
| The author cannot reach the model | `HELLO_NET` is `none`. Unset it or set `egress`. (Expected from the network classes; not exercised in this guide.) |
| `credential flag must be KIND:PATH`, or the supervisor rejects `--credential` | The supervisor got a malformed flag, or runs an older zai-core without the relay. The flag is `KIND:PATH`. |
| `sandbox supervisor requires a consumer-owned broker factory` | The node's supervisor is the bare `zai-core-sandbox`. Name your own: [jailed-node.md](jailed-node.md). |
| Archon refuses the plugin at connect | Archon is older than 0.20.0. Upgrade it, step 3. |
| `WORKFLOW_ID is missing` or `XDG_RUNTIME_DIR is not an absolute dir` from `jail.py` | You ran `jail.py` by hand. It reads both from the environment Archon provides. |

To find logs, inspect a failed run or resume one, see
[operations.md](operations.md).

## Build your own stage

The example is one stage. To build yours:

1. Read [jailed-node.md](jailed-node.md): the packet, the supervisor and the
   workflow node.
2. Read the [PLAYBOOK.md](../PLAYBOOK.md): the gated-stage pattern, the revision
   loop, judges, rubrics, and the build checklist.
3. Use only the supported imports in [PUBLIC-API.md](../PUBLIC-API.md).
4. Copy `examples/hello-note` and change `hello.py` (the packet, the checks, the
   domain write), the rubric, and the author prompt.
5. Keep the contracts in [contracts/](../contracts/) open while you work: the
   rubric schema and the execution policy are the two you will touch first.

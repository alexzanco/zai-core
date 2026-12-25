#!/usr/bin/env bash
# Run docs/quickstart.md as a reader would, but from a built wheel, outside the
# checkout, with a stub `claude` instead of a paid model.
#
#   uv build --wheel && scripts/quickstart_ci.sh dist/zai_core_python-*.whl
#
# Needs what the quickstart's steps 1 to 3 install (except Claude Code), with
# `archon` on PATH, and XDG_RUNTIME_DIR. It uses its own HOME, so your Archon
# and zai-core configuration are not touched.
#
# Two things differ from the reader: the example folder is copied instead of
# cloned, and it installs the wheel instead of the checkout.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
wheel="$(realpath "$1")"
work="$(mktemp -d "${QUICKSTART_TMP:-/tmp}/zai-quickstart-XXXXXX")"
# Archon keeps its workflow snapshots read-only.
if [ -z "${QUICKSTART_KEEP:-}" ]; then
  trap 'chmod -R u+w "$work"; rm -rf "$work"' EXIT
else
  echo "keeping $work" >&2
fi
mkdir -p "$work/home" "$work/bin"

cp -r "$repo/examples/hello-note" "$work/hello-note"
rm -rf "$work"/hello-note/{.venv,data,work,uv.lock}
sed -i "s|^zai-core-python = { path = \"../..\", editable = true }\$|zai-core-python = { path = \"$wheel\" }|" \
  "$work/hello-note/pyproject.toml"
grep -qF "$wheel" "$work/hello-note/pyproject.toml"

cp "$repo/tests/fixtures/stub_claude.sh" "$work/bin/claude"
(umask 077 && echo sk-ant-stub-quickstart-key >"$work/keyfile")
python3 "$repo/scripts/quickstart_commands.py" "$repo/docs/quickstart.md" >"$work/quickstart.sh"

cd "$work/hello-note"
run() {
  env -i HOME="$work/home" PATH="$work/bin:$PATH" XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" \
    UV_CACHE_DIR="$(uv cache dir)" KEYFILE="$work/keyfile" LANG=C.UTF-8 \
    ARCHON_TELEMETRY_DISABLED=1 ARCHON_USER_ID=quickstart "$@"
}
run bash -euxo pipefail "$work/quickstart.sh"

# What the run must have left behind: the wheel was used, one red and one green
# evaluation (so the jailed author ran twice), and the judged note committed.
run uv run -q python - <<'PY'
import json
import sqlite3

import zai_core

assert "site-packages" in zai_core.__file__, zai_core.__file__
db = sqlite3.connect("data/hello.sqlite")
(body,) = db.execute("select body from notes").fetchone()
assert body.strip() == "The jail held. The gate decided. Trusted code committed.", body
rows = db.execute("select verdict, report_json from zai_verdicts order by id")
verdicts = [(verdict, json.loads(report)) for verdict, report in rows]
assert [v for v, _ in verdicts][:2] == ["red", "green"], [v for v, _ in verdicts]
judge = [c for c in verdicts[1][1]["checks"] if c.get("judge")]
assert judge and judge[0]["status"] == "pass", verdicts[1][1]
print("quickstart: ok")
PY

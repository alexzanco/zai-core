#!/usr/bin/env bash
# Run examples/archon-check as docs/engines.md says, from a built wheel, with a
# stub `claude` instead of a paid model.
#
#   uv build --wheel && scripts/engines_archon_ci.sh dist/zai_core_python-*.whl
#
# Needs `uv`, `python3` and `archon` on PATH. It uses its own HOME, so your Archon
# configuration is not touched.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
wheel="$(realpath "$1")"
work="$(mktemp -d "${QUICKSTART_TMP:-/tmp}/zai-engines-XXXXXX")"
# Archon keeps its workflow snapshots read-only.
if [ -z "${QUICKSTART_KEEP:-}" ]; then
  trap 'chmod -R u+w "$work"; rm -rf "$work"' EXIT
else
  echo "keeping $work" >&2
fi
mkdir -p "$work/home"
cp -r "$repo/examples/archon-check" "$work/checked-note"
# The wheel, not the released package.
sed -i "s|^# dependencies = .*|# dependencies = [\"zai-core-python @ file://$wheel\"]|" \
  "$work/checked-note/gate.py"
grep -qF "$wheel" "$work/checked-note/gate.py"

cd "$work/checked-note"
run() {
  env -i HOME="$work/home" PATH="$PATH" LANG=C.UTF-8 \
    UV_CACHE_DIR="$(uv cache dir)" ARCHON_TELEMETRY_DISABLED=1 ARCHON_USER_ID=engines \
    CLAUDE_BIN_PATH="$work/checked-note/stub_claude.py" \
    ANTHROPIC_API_KEY=sk-ant-stub-engines-key STUB_LOG="$work/calls.log" "$@"
}
workflow() {
  run archon workflow run --workflow checked-note --project checked-note \
    --no-worktree --message "$1"
}
run archon project add --path . --folder --name checked-note

data="$work/home/.local/state/checked-note"
workflow "first run"
# One rejected draft, then one that passed.
printf 'wrote 35\nwrote 34.50\n' | diff - "$work/calls.log"
grep -qxF 'Heron lamp: 34.50 euro, ships on Monday.' "$data/note.md"
saved="$(stat -c '%i %y' "$data/note.md")"

workflow "second run"
# The producer was not asked again and the note was not written again.
printf 'wrote 35\nwrote 34.50\n' | diff - "$work/calls.log"
test "$(stat -c '%i %y' "$data/note.md")" = "$saved"

python3 -I - "$data/gate.db" <<'PY'
import sqlite3
import sys

db = sqlite3.connect(sys.argv[1])
assert db.execute("SELECT COUNT(*) FROM zai_drafts").fetchone() == (2,)
rows = db.execute("SELECT verdict FROM zai_verdicts ORDER BY id").fetchall()
assert [row[0] for row in rows][:2] == ["red", "green"], rows
(saves,) = db.execute(
    "SELECT COUNT(*) FROM zai_saves WHERE saved_hash IS NOT NULL"
).fetchone()
assert saves == 1, saves
print("engines (archon): ok")
PY

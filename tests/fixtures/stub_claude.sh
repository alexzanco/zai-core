#!/bin/sh
# Stands in for `claude -p` in the quickstart CI job: no model is called. It runs
# inside the jail, both as the author and as the judge.
set -eu
session=""
judge=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --session-id | --resume) shift; session="$1" ;;
    --json-schema) judge=1 ;;
  esac
  shift
done

# The credential stays on the host: the jail is pointed at the local relay.
case "${ANTHROPIC_BASE_URL:-}" in
  http://*) ;;
  *) echo "stub claude: no credential relay" >&2; exit 1 ;;
esac

if [ -n "$judge" ]; then
  cat >/dev/null
  printf '{"type":"result","is_error":false,"result":"","structured_output":{"status":"pass","reasons":[]}}\n'
  exit 0
fi

test -r /workspace/inputs/packet.json
# The first turn writes two sentences, so the gate is red once and the author is
# resumed; the second writes three.
if [ -e /workspace/output/note.md ]; then
  echo "The jail held. The gate decided. Trusted code committed." >/workspace/output/note.md
else
  echo "The jail held. The gate decided." >/workspace/output/note.md
fi
stage run-gate >&2
printf '{"type":"result","is_error":false,"result":"done","session_id":"%s"}\n' "$session"

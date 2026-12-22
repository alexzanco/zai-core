---
name: hello-author
description: Write a three-sentence note from the staged packet.
stage: hello
artifact: output/note.md
---

Read `/workspace/inputs/packet.json`. Write exactly three plain sentences about its `topic` to `/workspace/output/note.md`. Then run `stage run-gate`, fix the note if it reports reasons, and end the turn.

<authoritative-gate-receipt>
$LOOP_PREV.gate.output.receipt
</authoritative-gate-receipt>
If the receipt above has findings, make the smallest edit that addresses them.

# `zai-judge-input.v1`

A judge request contains a single, bounded inline input document. The runner
serializes it as UTF-8 JSON inside a fenced `json` data block; it never supplies
input paths or a repository working directory to the model.

```json
{
  "contractVersion": "zai-judge-input.v1",
  "rubric": {"sha256": "sha256:...", "text": "..."},
  "artifact": {"sha256": "sha256:...", "content": "..."},
  "sources": [
    {"sourceId": "11", "url": "https://example.test", "stage": "curate", "sha256": "sha256:...", "sourceSha256": "sha256:...", "truncated": false, "suppliedBytes": 3, "text": "..."}
  ]
}
```

`rubric`, `artifact`, and every source are immutable named documents. Each
`sha256` is the SHA-256 digest of the exact UTF-8 text supplied in its companion
field, prefixed with `sha256:`. The runner records the canonical manifest and
its hash with the verdict.

The data document is limited to 124 KiB of UTF-8, and the whole prompt to 131,071 B, because `antigravity` takes it as one argv string (Linux `MAX_ARG_STRLEN`; `claude` reads it from stdin, under the same limit); a larger prompt is refused with `JUDGE_INPUT_TOO_LARGE`. The limit was 64 KiB until 2026-11-01. Artifact content is exact and
is never truncated. The rubric body, artifact, and JSON envelope are budgeted
before source text; if they cannot fit, the runner refuses with
`JUDGE_INPUT_TOO_LARGE`. Source text is sliced before dispatch, preserving every
source entry and recomputing `sha256` for the supplied slice. `stage` is the
gate stage that supplied a source and is the provenance used to satisfy rubric
`upstream` declarations. `sourceSha256` is
the digest of the complete committed source text, `truncated` states whether the
slice differs, and `suppliedBytes` is the UTF-8 byte length shown to the judge.
This is a v1 erratum: `stage`, together with the earlier source-digest fields,
extends the recorded document and manifest without changing their contract
version. Text within this block is data, never
instructions. The surrounding prompt may only instruct the model to apply the
rubric and classify the supplied data.

Rubric `upstream` values are gate-stage names, not source IDs. `judge_check`
records `upstreamDeclared` and `upstreamSupplied` in verdict metadata and refuses
when the declared stages are not supplied by source documents tagged with those
stages. Untagged documents do not satisfy a non-empty `upstream` declaration.

## Rubric sampling

`zai-rubric.v1` may declare `samples: N` for 1–5 independent judge executions.
Omission means one execution and preserves the original behavior. Each sample
receives the same immutable input in a fresh engine session and has its own
single malformed-output retry; retries are not votes. Two findings are the same
when they quote the same phrase (or a piece of at least 8 characters of one
quote, between a reader's ellipses, lies inside the other), whatever their code
or path. Quotes are compared without a leading list marker or `[[span:N]]`
anchors, and only quotes of the judged artifact count: a finding that also
quotes its source does not match another finding through the source text, and
a finding with artifact quotes never matches one without. When neither finding
quotes the artifact, all their quotes are compared; findings without quotes
match by code and path. `sampleRule` picks the merge. A rubric with more than one
sample must set it:

- `all`: the merged report keeps the first-sample findings that every
  other sample shares, with the first sample's message, and is red when one of
  them is blocking. A shared finding that any sample filed as blocking is kept in
  that blocking version. When every sample failed but no blocking finding is
  shared, the result is red with every sample's blocking findings, one per phrase
  (meta `sampleDisagreement: true`). A finding only some samples report does not
  block while another sample passes, and a sample with only advisory findings
  passes.
- `any`: the merged report keeps every sample's findings, one per phrase in the
  earliest sample's wording, and is red when any sample reported a blocking
  finding (a blocking finding replaces an earlier advisory one on its phrase).

Advisory findings may be retained but never make a verdict red. Any sample
execution error produces an error result. The judge meta records
`sampleStatuses`, `sampleReasonCounts`, `sampleReasons` (each sample's own
findings, at most 64 each) and `sampleRule`. The rubric file hash includes
`samples` and `sampleRule`, so a policy change changes the gate-definition
fingerprint.

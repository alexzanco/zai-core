# Fetch Receipt Contract

Fetch is a trusted atomic transform: no untrusted author exists between
transport, extraction, and deterministic quality classification. It therefore
does not require a separately authored draft or verdict.

Every persisted fetch emits a receipt containing the URL, fetch metadata,
content and text hashes, content and text byte sizes, content-addressed raw
path, status, and failure classification. A `committed` receipt references the
canonical source row. A `rejected` receipt has no source row and is diagnostic
only; its raw snapshot is retained for deterministic re-extraction or operator
review, never as canonical evidence. A raw file with no receipt is an orphan
and likewise cannot be treated as canonical evidence.

The transport budget is 50 MiB per fetch operation. HTTP response bytes and a
Playwright-rendered fallback share that single budget. A response with an
oversized declared length is rejected before its body is read; all other
responses are stopped at budget plus one byte and return a typed resource-limit
error with observed and allowed sizes.

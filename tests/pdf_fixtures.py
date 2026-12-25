"""Small builders for hostile PDFs; a bomb is never held expanded."""

from __future__ import annotations

import io
import zlib


def blank_stream(head: bytes, blank_mb: int) -> bytes:
    """A compressed content stream that expands by `blank_mb` MiB of spaces."""
    compressor = zlib.compressobj(9)
    parts = [compressor.compress(head)]
    parts += [compressor.compress(b" " * (1 << 20)) for _ in range(blank_mb)]
    return b"".join(parts) + compressor.flush()


def pdf(compressed_streams: list[bytes]) -> bytes:
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    kids = []
    for stream in compressed_streams:
        number = len(objects) + 1
        objects.append(
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents %d 0 R"
            b"/Resources<</Font<</F1 3 0 R>>>>>>" % (number + 1)
        )
        objects.append(
            b"<</Filter/FlateDecode/Length %d>>\nstream\n" % len(stream)
            + stream
            + b"\nendstream"
        )
        kids.append(b"%d 0 R" % number)
    objects[1] = b"<</Type/Pages/Kids[%s]/Count %d>>" % (b" ".join(kids), len(kids))
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.write(b"".join(b"%010d 00000 n \n" % offset for offset in offsets))
    out.write(
        b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF"
        % (len(objects) + 1, xref)
    )
    return out.getvalue()


def text_pages(count: int, lines: int = 45) -> bytes:
    def page(number: int) -> bytes:
        text = b"".join(
            b"(page %d line %d the quick brown fox jumps over the lazy dog) Tj "
            b"0 -16 Td\n" % (number, line)
            for line in range(lines)
        )
        return zlib.compress(b"BT /F1 10 Tf 50 760 Td\n" + text + b"ET", 9)

    return pdf([page(number) for number in range(count)])

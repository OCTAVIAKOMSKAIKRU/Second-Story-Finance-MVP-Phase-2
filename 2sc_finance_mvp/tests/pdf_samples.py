"""Small synthetic PDFs built byte by byte, for the statement-problem tests. No real statement, no dependency.

- text_pdf(lines): a page with text in it (not an ABSA statement).
- blank_pdf(): a page with no text at all, as a scan or photo saved as PDF looks to a text reader.
- locked_pdf(): a password-protected PDF (standard security handler, revision 2, user password "synthetic").
  Opening it with no password fails at the password check, which is the path under test; its page is not readable.
"""
import hashlib
import struct

_PAD = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")


def _rc4(key, data):
    s = list(range(256)); j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256; s[i], s[j] = s[j], s[i]
    i = j = 0; out = bytearray()
    for b in data:
        i = (i + 1) % 256; j = (j + s[i]) % 256; s[i], s[j] = s[j], s[i]
        out.append(b ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


def _build(objects, trailer_extra=b""):
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R " % (len(objects) + 1) + trailer_extra + b">>\nstartxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)


def _page(content):
    stream = b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
    return [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            stream,
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]


def text_pdf(lines=("SYNTHETIC SAMPLE DOCUMENT", "This is not a bank statement.")):
    body = b"BT /F1 12 Tf 72 770 Td " + b" ".join(b"(%s) Tj 0 -16 Td" % l.encode() for l in lines) + b" ET"
    return _build(_page(body))


def blank_pdf():
    return _build(_page(b"0 0 0 rg 72 600 200 100 re f"))   # a filled box: something drawn, no text


def locked_pdf(user_password=b"synthetic", owner_password=b"synthetic-owner"):
    pad = lambda p: (p + _PAD)[:32]
    file_id = hashlib.md5(b"synthetic-locked-sample").digest()
    perms = -44
    o = _rc4(hashlib.md5(pad(owner_password)).digest()[:5], pad(user_password))
    key = hashlib.md5(pad(user_password) + o + struct.pack("<i", perms) + file_id).digest()[:5]
    u = _rc4(key, _PAD)
    enc = b"<< /Filter /Standard /V 1 /R 2 /O <%s> /U <%s> /P %d >>" % (o.hex().encode(), u.hex().encode(), perms)
    objects = _page(b"BT /F1 12 Tf 72 770 Td (unreadable without the password) Tj ET") + [enc]
    return _build(objects, b"/Encrypt 6 0 R /ID [<%s> <%s>] " % (file_id.hex().encode(), file_id.hex().encode()))

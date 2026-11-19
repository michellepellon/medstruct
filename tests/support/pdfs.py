# Builds invented PDFs in memory for tests: image-only pages at 200 dots per inch, and
# a fillable form written out object by object.
import io

from PIL import Image, ImageDraw

# Where the form's one text field sits on its US Letter page, in PDF points from the bottom
# left: (left, bottom, right, top).
FORM_FIELD_BOX = (200, 700, 500, 740)
FORM_PAGE_WIDTH = 612


def make_pdf(sizes: list[tuple[int, int]], *, text: str | None = None) -> bytes:
    """Return a PDF with one blank page per (width, height) in pixels at 200 dpi.

    If text is given, one line of it is drawn near the top of each page.
    """
    images = []
    for size in sizes:
        image = Image.new("L", size, 255)
        if text is not None:
            ImageDraw.Draw(image).text((20, 20), text, fill=0)
        images.append(image)
    out = io.BytesIO()
    images[0].save(out, format="PDF", resolution=200.0, save_all=True, append_images=images[1:])
    return out.getvalue()


def _stream(entries: bytes, content: bytes) -> bytes:
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (entries, len(content), content)


def make_form_pdf(
    value: str, *, appearance: bool, xfa: bool = False, needs_rendering: bool = False
) -> bytes:
    """Return a one-page fillable PDF: the label "Member ID:" and a text field holding `value`.

    The field sits in FORM_FIELD_BOX. With `appearance` it carries its own appearance stream,
    as a form saved by a viewer does; without, the viewer must draw the value itself. `xfa`
    adds an XFA entry to the form, and `needs_rendering` marks the document as one a viewer
    must lay out from that entry: a dynamic XFA form.
    """
    text = value.encode("ascii")
    form = b"/Fields [5 0 R] /DA (/Helv 24 Tf 0 g) /DR << /Font << /Helv 6 0 R >> >>"
    if xfa:
        form += b" /XFA 8 0 R"
    catalog = b"<< /Type /Catalog /Pages 2 0 R /AcroForm << %s >>" % form
    if needs_rendering:
        catalog += b" /NeedsRendering true"
    field = (
        b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (member_id) /V (%s) "
        b"/Rect [%d %d %d %d] /P 3 0 R /F 4 /DA (/Helv 24 Tf 0 g)" % (text, *FORM_FIELD_BOX)
    )
    if appearance:
        field += b" /AP << /N 7 0 R >>"
    fonts = b"/Resources << /Font << /Helv 6 0 R >> >>"
    objects = [
        catalog + b" >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R %s "
        b"/Annots [5 0 R] >>" % fonts,
        _stream(b"", b"BT /Helv 18 Tf 72 720 Td (Member ID:) Tj ET"),
        field + b" >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(
            b"/Type /XObject /Subtype /Form /BBox [0 0 300 40] %s" % fonts,
            b"/Tx BMC BT /Helv 24 Tf 0 g 2 10 Td (%s) Tj ET EMC" % text,
        ),
        _stream(b"", b'<xdp:xdp xmlns:xdp="http://ns.adobe.com/xdp/"></xdp:xdp>'),
    ]
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        start,
    )
    return bytes(out)

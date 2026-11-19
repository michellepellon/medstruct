# Turns a PDF or an image file into one greyscale PNG image per page.
# It says what the file is and gives digests of the file and of every page.
import bisect
import hashlib
import io
import itertools
import math
import os
import struct
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import BinaryIO

import pypdfium2  # type: ignore[import-untyped]  # it ships no type information
from PIL import Image, ImageOps, UnidentifiedImageError

from medstruct.debug_guard import refusal_at_debug
from medstruct.errors import TooManyPages, UnreadableFile

DOTS_PER_INCH = 200
# The model's image limits, from https://platform.claude.com/docs/en/build-with-claude/vision
# (read 2026-11-17): an image costs one visual token per 28 by 28 pixel square, counting part
# squares, and may have a long edge of at most 2576 pixels and cost at most 4784 visual
# tokens. The endpoint shrinks a larger image, keeping its shape.
MAX_LONG_EDGE = 2576
MAX_VISUAL_TOKENS = 4784
_PATCH = 28
# Amazon Bedrock takes one image of at most 5 MB after base64 encoding, which makes it a third
# larger: 5,000,000 base64 bytes hold 3,750,000 raw. Less a margin, 3,700,000 raw bytes encode
# to 4,933,336, under the limit whether 5 MB means 5,000,000 or 5,242,880 bytes.
MAX_PNG_BYTES = 3_700_000
# The most pixels a frame of an image file may have, checked before its pixels are decoded. A
# PDF page needs no such bound: it is drawn straight at a size within the model's limits.
MAX_PAGE_PIXELS = 40_000_000
# One model request holds at most this many pages, and page images of at most this many bytes
# in all. Bedrock refuses a request body over 25,000,000 bytes and base64 makes an image a
# third larger, so 15,000,000 bytes of images become 20,000,000, well under that. Each image
# is at most MAX_PNG_BYTES, so four always fit in one request.
MAX_PAGES_PER_REQUEST = 20
MAX_REQUEST_PNG_BYTES = 15_000_000
_POINTS_PER_INCH = 72
# How a page the sort calls blank is checked without a model. A fax machine prints its header
# line within the top or the bottom HEADER_BAND of a page's height. A pixel is ink when it is
# more than INK_DARKER_BY grey levels darker than the paper. A page called blank may have at
# most MOST_INK_ON_A_BLANK_PAGE of its body in ink. The three numbers come from a measure of
# 129 real fax pages on 2026-11-17: the three blank ones had no ink at all below the header
# line, the least-inked written page had 0.002, and the next 0.006.
HEADER_BAND = 0.04
INK_DARKER_BY = 64
MOST_INK_ON_A_BLANK_PAGE = 0.0005

# What a file is, decided from its content. A PDF has this mark in its first kilobyte.
_PDF_MARK = b"%PDF-"
_PDF_MARK_WITHIN = 1024
PDF_MEDIA_TYPE = "application/pdf"
# The image formats the library opens, as Pillow names them, with their media types. Pillow
# can open many more, some through outside programs; only these are offered to it.
IMAGE_MEDIA_TYPES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "TIFF": "image/tiff",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "WEBP": "image/webp",
}
# The format Pillow reports for a file it opened through one of those. A JPEG that carries a
# Multi-Picture index opens as MPO; it is a JPEG, and gives its first picture as one page. A
# format missing here is refused, never looked up blind.
_MEDIA_TYPE_OF_OPENED = {**IMAGE_MEDIA_TYPES, "MPO": "image/jpeg"}
_NOT_A_KNOWN_FORMAT = (
    "the file is neither a PDF nor an image in one of these formats: "
    "PNG, JPEG, TIFF, GIF, BMP, WebP"
)
# A dynamic XFA form keeps its pages in its XFA entry for a viewer to lay out, and its catalog
# says so (NeedsRendering true); PDFium reports it as FORMTYPE_XFA_FULL. A PDFium built without
# XFA cannot lay it out, and would draw only the placeholder page the PDF itself holds, which
# would be read as an empty document. So such a file is refused.
_DYNAMIC_XFA = "the PDF is a dynamic XFA form, which the library cannot draw"
# What Pillow raises for a file it cannot read: a broken or truncated file, a frame past the
# last, a malformed header, or one over twice its own pixel limit. Its warning over that limit
# is raised only where the host has made warnings errors.
_PILLOW_ERRORS = (
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
    IndexError,
    KeyError,
    TypeError,
    ZeroDivisionError,
    struct.error,
    Image.DecompressionBombError,
    Image.DecompressionBombWarning,
)
# Pillow's loggers that write an image file's own content at DEBUG, after their parent (read
# in the source of Pillow 13.0.0). "PIL.TiffImagePlugin" logs every tag of 32 bytes or fewer,
# and it reads a TIFF's tags and the EXIF of a JPEG, a PNG and a WebP alike: a scanner or a fax
# server puts sender lines, subjects and file names there. "PIL.PngImagePlugin" logs each
# chunk's type and the name of a colour profile. Pillow's other loggers write nothing of a file
# in the formats offered, and nothing of a PDF's page, which Pillow only encodes.
_PILLOW_LOGGERS = ("PIL", "PIL.PngImagePlugin", "PIL.TiffImagePlugin")
# Modes whose pixels are 8 bits or fewer per channel, which turn cleanly into 8-bit grey.
_EIGHT_BIT_MODES = frozenset(
    {"1", "L", "LA", "La", "P", "PA", "RGB", "RGBA", "RGBa", "RGBX", "CMYK", "YCbCr"}
)

# A file as a caller passes it: a path, the file's bytes (bytes, bytearray or memoryview), or a
# file open for reading in binary.
FileSource = str | os.PathLike[str] | bytes | bytearray | memoryview | BinaryIO

# pypdfium2 is not thread-safe, so one thread at a time may use it.
_pdfium_lock = threading.Lock()

# Pillow turns counterclockwise; a page turns clockwise.
_CLOCKWISE = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}


@dataclass(frozen=True)
class Page:
    """One page of a file as a greyscale PNG image within the model's size limits.

    `number` is the page's place in the file, counting from 1; `width` and `height` are in
    pixels; `ink` is the share of the page's body, as first drawn, that is much darker than
    its paper (`ink_of`); `sha256` is the hex digest of the PNG. Printing a page shows its
    size, never its image.
    """

    number: int
    png: bytes = field(repr=False)
    width: int
    height: int
    ink: float
    # The hex SHA-256 digest of `png`, worked out from it.
    sha256: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sha256", hashlib.sha256(self.png).hexdigest())

    def turned(self, degrees: int) -> "Page":
        """Return this page turned clockwise by 0, 90, 180 or 270 degrees.

        Raises:
            ValueError: any other angle.
        """
        if degrees == 0:
            return self
        if degrees not in _CLOCKWISE:
            raise ValueError("degrees must be 0, 90, 180 or 270")
        # The page turned is the same page, so it keeps the ink of the page as first drawn.
        with Image.open(io.BytesIO(self.png)) as image:
            turned = image.transpose(_CLOCKWISE[degrees])
            return _page_from_image(self.number, turned, ink=self.ink)


def visual_tokens(width: int, height: int) -> int:
    """What an image of this size costs the model: one token per 28 by 28 pixel square."""
    return math.ceil(width / _PATCH) * math.ceil(height / _PATCH)


def fitted_size(width: int, height: int) -> tuple[int, int]:
    """The largest size of this shape within both of the model's image limits.

    A size already within them comes back as it is; none is enlarged. This follows the
    documentation's own reference: a search along the long edge, the short edge rounded to
    keep the shape.
    """
    if _within_limits(width, height):
        return width, height
    if height > width:
        short, long = fitted_size(height, width)
        return long, short
    shape = width / height
    fits, too_big = 1, width
    while fits + 1 < too_big:
        middle = (fits + too_big) // 2
        if _within_limits(middle, max(round(middle / shape), 1)):
            fits = middle
        else:
            too_big = middle
    return fits, max(round(fits / shape), 1)


def _within_limits(width: int, height: int) -> bool:
    return max(width, height) <= MAX_LONG_EDGE and visual_tokens(width, height) <= MAX_VISUAL_TOKENS


def first_pages_for_one_request(pages: Sequence[Page], *, at_least: int = 1) -> list[Page]:
    """The first of these pages that one model request can hold.

    That is at most MAX_PAGES_PER_REQUEST pages with at most MAX_REQUEST_PNG_BYTES of images
    in all, but never fewer than `at_least` pages when there are that many. Each image is at
    most MAX_PNG_BYTES (3,700,000 bytes), so four pages always fit.
    """
    taken: list[Page] = []
    size = 0
    for page in pages:
        full = len(taken) == MAX_PAGES_PER_REQUEST or size + len(page.png) > MAX_REQUEST_PNG_BYTES
        if full and len(taken) >= at_least:
            break
        taken.append(page)
        size += len(page.png)
    return taken


@dataclass(frozen=True)
class LoadedFile:
    """A file as the library loaded it: what it is, what identifies it, and its pages.

    `media_type` is decided by the file's content, never its name. `sha256` is the hex digest
    of the file's bytes exactly as given and `size` how many there are. Printing one shows no
    bytes.
    """

    media_type: str
    sha256: str
    size: int
    pages: list[Page]


def load_file(source: FileSource, *, max_pages: int = 100) -> LoadedFile:
    """Read a PDF or an image file and return its pages as greyscale PNG images.

    `source` is a path, the file's bytes as bytes, bytearray or memoryview, or a file open for
    reading in binary, whose `read()` gives one of those three. A file is a PDF when `%PDF-`
    is in its first 1024 bytes; otherwise it must be a PNG, JPEG, TIFF, GIF, BMP or WebP
    image. Every frame of a TIFF is a page; the other image formats give their first frame.
    An image is turned as its EXIF orientation says and laid over white where it is
    transparent. A PDF page is drawn at 200 dpi, or less where that keeps it within the
    model's image limits, with the values typed into its form fields; an image over the limits
    is shrunk once. Each image's long edge is then at most 2576 pixels, it costs at most 4784
    visual tokens, and each PNG is at most 3,700,000 bytes.

    Raises:
        TooManyPages: the file has more than `max_pages` pages or frames.
        UnreadableFile: the source is none of those, the file cannot be read, is neither a
            PDF nor an image in one of those formats, has no pages, is a dynamic XFA form, or
            has a page that cannot be drawn, is too large, or has pixels that are not 8-bit.
            The message never quotes the file.
        LoggerAtDebug: the file is an image and one of Pillow's loggers is enabled for
            DEBUG, where Pillow would log the file's own tags; the file was not opened.
    """
    data = _read_bytes(source)
    if _PDF_MARK in data[:_PDF_MARK_WITHIN]:
        media_type, pages = PDF_MEDIA_TYPE, _pdf_pages(data, max_pages)
    else:
        media_type, pages = _image_pages(data, max_pages)
    return LoadedFile(
        media_type=media_type,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        pages=pages,
    )


def _pdf_pages(data: bytes, max_pages: int) -> list[Page]:
    # Each error is raised outside the handler that caught PDFium's, so it carries nothing of
    # the file.
    with _pdfium_lock:
        try:
            document = pypdfium2.PdfDocument(data)
        except pypdfium2.PdfiumError:
            document = None
        if document is None:
            raise UnreadableFile("the file is not a PDF the library can open")
        pages = None
        failure = "a page of the PDF could not be drawn"
        try:
            if document.get_formtype() == pypdfium2.raw.FORMTYPE_XFA_FULL:
                failure = _DYNAMIC_XFA
            else:
                # PDFium draws the value typed into a form field only once the form layer is
                # started, and pypdfium2 says to start it right after the document opens,
                # before its length is read or a page is fetched. A PDF with no form is left
                # as it is. The locked build of PDFium has no script engine, so this runs no
                # script from the file; a test fails if a build ever has one.
                document.init_forms()
                count = len(document)
                if count > max_pages:
                    raise TooManyPages(max_pages)
                pages = [_draw_page(document, index) for index in range(count)]
        except pypdfium2.PdfiumError:
            pass
        finally:
            document.close()
        if pages is None:
            raise UnreadableFile(failure)
        return pages


def _image_pages(data: bytes, max_pages: int) -> tuple[str, list[Page]]:
    """The media type and the pages of an image file in one of the formats offered."""
    # Pillow writes a file's own tags to its loggers at DEBUG, so the file is not opened while
    # one of them is enabled for DEBUG.
    refusal = refusal_at_debug(
        _PILLOW_LOGGERS, would_log="the image file's own tags", undone="the file was not opened"
    )
    if refusal is not None:
        raise refusal
    # Pillow's errors can quote the file, so each is swapped for a fixed message here and the
    # library's own error is raised after the handler.
    #
    # Pillow warns (DecompressionBombWarning) when an image is over its own pixel limit and
    # refuses one over twice that. Its limit is far above MAX_PAGE_PIXELS, so an image it
    # warns about is then refused here before any pixel is decoded. The warning holds only a
    # pixel count. It is not made an error: changing warning filters is process-wide and not
    # safe while other threads load files.
    failure = None
    try:
        image = Image.open(io.BytesIO(data), formats=list(IMAGE_MEDIA_TYPES))
    except UnidentifiedImageError:
        failure = _NOT_A_KNOWN_FORMAT
    except _PILLOW_ERRORS:
        failure = "the image could not be read"
    if failure is not None:
        raise UnreadableFile(failure)
    with image:
        media_type = _MEDIA_TYPE_OF_OPENED.get(str(image.format))
        if media_type is None:
            raise UnreadableFile(_NOT_A_KNOWN_FORMAT)
        # Every frame of a TIFF is a page; the other formats give their first frame.
        count = _tiff_frames(image, max_pages) if image.format == "TIFF" else 1
        if count is None:
            raise UnreadableFile("the image could not be read")
        if count > max_pages:
            raise TooManyPages(max_pages)
        pages = []
        for index in range(count):
            frame, failure = _grey_frame(image, index)
            if frame is None:
                raise UnreadableFile(failure or "the image could not be read")
            pages.append(_page_from_image(index + 1, frame))
    return media_type, pages


def _tiff_frames(image: Image.Image, max_pages: int) -> int | None:
    """How many frames the TIFF has, or `max_pages + 1` when it has more; None if broken.

    The frames are visited one at a time and the walk stops one past `max_pages`, so a file
    with a huge number of frames costs no more than one at the limit. Pillow's own count
    walks every frame, and its check for looping frames makes that walk quadratic.
    """
    for index in range(1, max_pages + 1):
        try:
            image.seek(index)
        except EOFError:
            return index
        except _PILLOW_ERRORS:
            return None
    return max_pages + 1


def _grey_frame(image: Image.Image, index: int) -> tuple[Image.Image | None, str | None]:
    """One frame, turned upright, over white, in 8-bit grey; or None and why not.

    The frame's size is checked before its pixels are decoded.
    """
    try:
        image.seek(index)
    except _PILLOW_ERRORS:
        return None, "a frame of the image could not be read"
    width, height = image.size
    if width * height > MAX_PAGE_PIXELS:
        return None, "a page is too large to draw"
    if image.mode not in _EIGHT_BIT_MODES:
        return None, "the image's pixels are not 8-bit, so it cannot be made grey"
    try:
        frame = ImageOps.exif_transpose(image)
        if frame.mode in {"LA", "La", "PA", "RGBA", "RGBa"} or "transparency" in frame.info:
            white = Image.new("RGBA", frame.size, (255, 255, 255, 255))
            white.alpha_composite(frame.convert("RGBA"))
            frame = white
        grey = frame.convert("L")
    except _PILLOW_ERRORS:
        return None, "a frame of the image could not be read"
    return grey, None


_BYTES = (bytes, bytearray, memoryview)
_NOT_BINARY = "the file did not give bytes; open it for reading in binary"


def _read_bytes(source: object) -> bytes:
    """The file's bytes. Anything but bytes is refused, so no reader takes text for a path."""
    if isinstance(source, _BYTES):
        return bytes(source)
    failure = None
    data: object = None
    try:
        if isinstance(source, str | os.PathLike):
            with open(source, "rb") as file:
                data = file.read()
        elif callable(getattr(source, "read", None)):
            data = source.read()  # type: ignore[attr-defined]  # checked just above
        else:
            failure = "the source is not a path, bytes, or a file open for reading in binary"
    except UnicodeDecodeError:
        # A file open in text mode decodes what it reads; a PDF's bytes fail to decode, and
        # that error holds the whole file.
        failure = _NOT_BINARY
    except (OSError, ValueError):
        # ValueError: a file that is closed, for one.
        failure = "the file could not be read"
    # Raised outside the handler, so the error carries no trace of the one it replaces.
    if failure is not None:
        raise UnreadableFile(failure)
    if not isinstance(data, _BYTES):
        raise UnreadableFile(_NOT_BINARY)
    return bytes(data)


def _draw_page(document: pypdfium2.PdfDocument, index: int) -> Page:
    """Draw a page straight at the largest size within the limits, at 200 dpi at most.

    The drawn image is never resized, so it is shrunk once at most: here, by its scale. A
    page of any size in points is drawn this way, so none is too large to draw.
    """
    page = document[index]
    try:
        # pypdfium2 makes the image ceil(points * scale) pixels on each side, from these same
        # two numbers, in the same floating point.
        width_points, height_points = page.get_width(), page.get_height()
        scale = DOTS_PER_INCH / _POINTS_PER_INCH
        full = (math.ceil(width_points * scale), math.ceil(height_points * scale))
        fitted = fitted_size(*full)
        if fitted != full:
            # points * scale <= full on each side, so points * scale * ratio <= fitted, and
            # the factor 1 - 1e-9 puts it at least fitted * 1e-9 (1e-9 or more) below.
            # Floating point error here is under 1e-11, so rounding up gives at most
            # `fitted` on each side, and a size no larger on either side is within both
            # limits. No drawn page can come out over them.
            scale *= min(fitted[0] / full[0], fitted[1] / full[1]) * (1 - 1e-9)
        image = page.render(scale=scale, grayscale=True).to_pil().convert("L")
    finally:
        page.close()
    return _page_from_image(index + 1, image)


def _page_from_image(number: int, image: Image.Image, *, ink: float | None = None) -> Page:
    """Shrink once to fit the model's limits if it is over them, then until the PNG fits.

    The page's ink is worked out from the image as drawn, unless the page's ink is given.
    """
    fitted = fitted_size(*image.size)
    if fitted != image.size:
        image = image.resize(fitted, Image.Resampling.LANCZOS)
    png = _encode(image)
    while len(png) > MAX_PNG_BYTES:
        image = _resized(image, 0.9)
        png = _encode(image)
    return Page(
        number=number,
        png=png,
        width=image.width,
        height=image.height,
        ink=ink_of(image) if ink is None else ink,
    )


def ink_of(image: Image.Image) -> float:
    """The share of a grey page's body that is much darker than its paper, from 0 to 1.

    The body is the page less the top and the bottom HEADER_BAND of its height, where a fax
    machine prints its header line. The paper is the median grey level of the body, so a dark
    or a grey scan is measured against itself. A pixel is ink when it is more than
    INK_DARKER_BY levels darker than the paper.

    It checks a page the sort calls blank: over MOST_INK_ON_A_BLANK_PAGE, the page has marks.
    It cannot catch a page with fewer than about 25 printed characters, or writing fainter
    than INK_DARKER_BY levels, such as light pencil. It wrongly flags a speckled or a
    bordered scan of an empty page.
    """
    band = round(image.height * HEADER_BAND)
    levels = image.crop((0, band, image.width, image.height - band)).histogram()
    pixels = sum(levels)
    paper = bisect.bisect_left(list(itertools.accumulate(levels)), pixels / 2)
    return sum(levels[: max(paper - INK_DARKER_BY, 0)]) / pixels


def _resized(image: Image.Image, factor: float) -> Image.Image:
    size = (max(1, round(image.width * factor)), max(1, round(image.height * factor)))
    return image.resize(size, Image.Resampling.LANCZOS)


def _encode(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()

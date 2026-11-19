# Tests for turning a PDF or an image file into page images: pages, limits, inputs, errors.
# They use invented PDFs and images made in memory.
import base64
import hashlib
import io
import logging
import random
import re

import pypdfium2
import pytest
from PIL import Image, ImageDraw, ImageFont, ImageOps, TiffImagePlugin
from support.images import make_image, png_claiming_size
from support.pdfs import FORM_FIELD_BOX, FORM_PAGE_WIDTH, make_form_pdf, make_pdf

from medstruct import pages
from medstruct.errors import LoggerAtDebug, TooManyPages, UnreadableFile
from medstruct.pages import (
    HEADER_BAND,
    MAX_LONG_EDGE,
    MAX_PNG_BYTES,
    MAX_VISUAL_TOKENS,
    MOST_INK_ON_A_BLANK_PAGE,
    fitted_size,
    load_file,
    visual_tokens,
)


def test_loads_every_page_as_png():
    pages = load_file(make_pdf([(850, 1100)] * 3)).pages
    assert [page.number for page in pages] == [1, 2, 3]
    assert pages[0].png[:8] == b"\x89PNG\r\n\x1a\n"
    assert (pages[0].width, pages[0].height) == (850, 1100)


def within_limits(page):
    return (
        max(page.width, page.height) <= MAX_LONG_EDGE
        and visual_tokens(page.width, page.height) <= MAX_VISUAL_TOKENS
    )


def test_a_large_page_is_drawn_within_both_model_limits():
    page = load_file(make_pdf([(3400, 4400)])).pages[0]
    assert within_limits(page)
    assert (page.width, page.height) == fitted_size(1700, 2200)


def test_too_many_pages_is_an_error_not_a_cut():
    with pytest.raises(TooManyPages) as caught:
        load_file(make_pdf([(850, 1100)] * 4), max_pages=3)
    assert caught.value.limit == 3
    assert str(caught.value) == "the file has more than 3 pages"


def test_a_broken_file_raises_without_quoting_it():
    with pytest.raises(UnreadableFile) as caught:
        load_file(b"%PDF-1.4 Jane Roe 123-45-6789")
    assert "Jane" not in str(caught.value) and "123-45" not in str(caught.value)
    assert caught.value.__context__ is None


def test_turning_a_page_swaps_its_sides():
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    assert (page.turned(90).width, page.turned(90).height) == (page.height, page.width)
    assert page.turned(0) == page


def test_accepts_a_path_bytes_and_an_open_file(tmp_path):
    data = make_pdf([(850, 1100)])
    path = tmp_path / "fax.pdf"
    path.write_bytes(data)
    with path.open("rb") as open_file:
        from_file = load_file(open_file).pages
    assert len(load_file(path).pages) == len(load_file(data).pages) == len(from_file) == 1


def test_a_very_large_pdf_page_is_drawn_within_the_limits():
    # 3000 by 4000 points is 8334 by 11112 pixels at 200 dpi, 92 million in all.
    document = pypdfium2.PdfDocument.new()
    document.new_page(3000, 4000)
    out = io.BytesIO()
    document.save(out)
    page = load_file(out.getvalue()).pages[0]
    assert within_limits(page)


def test_a_page_prints_its_size_never_its_bytes():
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    shown = repr(page) + str(page)
    assert "PNG" not in shown and "x89" not in shown
    assert "width=850" in shown


def test_a_pdf_with_no_pages_is_refused():
    out = io.BytesIO()
    pypdfium2.PdfDocument.new().save(out)
    with pytest.raises(UnreadableFile):
        load_file(out.getvalue())


def test_a_page_turns_only_by_a_quarter_turn():
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    with pytest.raises(ValueError):
        page.turned(45)


def test_a_page_that_cannot_be_drawn_is_refused(monkeypatch):
    def fail(*args, **kwargs):
        raise pypdfium2.PdfiumError("INVENTED")

    monkeypatch.setattr(pypdfium2.PdfPage, "render", fail)
    with pytest.raises(UnreadableFile) as caught:
        load_file(make_pdf([(850, 1100)]))
    assert "INVENTED" not in str(caught.value) and caught.value.__context__ is None


def test_a_path_that_cannot_be_read_is_refused(tmp_path):
    with pytest.raises(UnreadableFile) as caught:
        load_file(tmp_path / "missing.pdf")
    assert "missing" not in str(caught.value) and caught.value.__context__ is None


def test_a_png_cap_whose_base64_fits_bedrocks_five_megabyte_image_limit():
    # Bedrock's limit on one image is 5 MB after base64, whether 5,000,000 or 5,242,880 bytes.
    assert len(base64.b64encode(bytes(MAX_PNG_BYTES))) <= 5_000_000


def test_a_page_whose_png_is_over_the_cap_is_shrunk_until_it_fits():
    # Noise does not compress, so this page's first PNG is over the cap. It is drawn at 200 dpi
    # as it is: 1932 by 1932 is within the model's limits, so nothing smooths the noise first.
    side = 1932
    assert fitted_size(side, side) == (side, side)
    noise = Image.frombytes("L", (side, side), random.Random(7).randbytes(side * side))
    out = io.BytesIO()
    noise.save(out, format="PDF", resolution=200.0)
    page = load_file(out.getvalue()).pages[0]
    assert len(page.png) <= MAX_PNG_BYTES
    assert page.width < side and page.height < side


def test_a_file_whose_read_fails_is_refused():
    class Broken(io.BytesIO):
        def read(self, *args):
            raise OSError("INVENTED")

    with pytest.raises(UnreadableFile) as caught:
        load_file(Broken())
    assert "INVENTED" not in str(caught.value) and caught.value.__context__ is None


# Input that is not bytes.


def test_accepts_a_bytearray_and_a_memoryview():
    data = make_pdf([(850, 1100)])
    assert len(load_file(bytearray(data)).pages) == len(load_file(memoryview(data)).pages) == 1


def test_accepts_a_file_whose_read_gives_a_bytearray_or_a_memoryview():
    data = make_pdf([(850, 1100)])
    for given in (bytearray(data), memoryview(data)):

        class Reader(io.RawIOBase):
            def read(self, *args, value=given):
                return value

        assert len(load_file(Reader()).pages) == 1


def test_a_file_open_in_text_mode_is_refused_without_quoting_it(tmp_path):
    path = tmp_path / "fax.txt"
    path.write_text("Jane Roe 123-45-6789")
    with path.open() as text_file, pytest.raises(UnreadableFile) as caught:
        load_file(text_file)
    assert "Jane" not in str(caught.value) and "123-45" not in str(caught.value)
    assert "binary" in str(caught.value)


@pytest.mark.parametrize("source", [12345, None, ["Jane Roe"]], ids=["number", "none", "list"])
def test_a_source_that_is_neither_a_path_bytes_nor_a_file_is_refused(source):
    with pytest.raises(UnreadableFile) as caught:
        load_file(source)
    assert "Jane" not in str(caught.value) and "12345" not in str(caught.value)


def test_turning_a_page_a_quarter_clockwise_moves_its_top_left_to_its_top_right():
    page = load_file(make_pdf([(850, 1100)], text="MARK")).pages[0]
    with Image.open(io.BytesIO(page.turned(90).png)) as image:
        _, _, right, bottom = ImageOps.invert(image.convert("L")).getbbox()
    assert right > image.width * 3 / 4 and bottom < image.height / 4


def test_a_pdf_opened_in_text_mode_is_refused_without_carrying_the_file(tmp_path):
    path = tmp_path / "fax.pdf"
    path.write_bytes(make_pdf([(850, 1100)], text="JANE ROE 123"))
    with path.open(encoding="utf-8") as text_file, pytest.raises(UnreadableFile) as caught:
        load_file(text_file)
    assert "binary" in str(caught.value) and "JANE" not in str(caught.value)
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_a_closed_file_is_refused(tmp_path):
    path = tmp_path / "fax.pdf"
    path.write_bytes(make_pdf([(850, 1100)]))
    with path.open("rb") as closed:
        pass
    with pytest.raises(UnreadableFile, match="could not be read") as caught:
        load_file(closed)
    assert caught.value.__context__ is None


# Fillable PDF forms.


def dark_pixels_in_the_field(page):
    """How many dark pixels a page of the invented form has inside its text field's box."""
    scale = page.width / FORM_PAGE_WIDTH
    left, bottom, right, top = (round(edge * scale) for edge in FORM_FIELD_BOX)
    with Image.open(io.BytesIO(page.png)) as image:
        box = image.crop((left, page.height - top, right, page.height - bottom))
        return sum(box.histogram()[:128])


@pytest.mark.parametrize("appearance", [True, False], ids=["own-appearance", "no-appearance"])
def test_a_value_typed_into_a_pdf_form_field_is_drawn(appearance):
    # A field saved with its own appearance stream, and one the viewer must draw itself.
    filled = load_file(make_form_pdf("INV-778899", appearance=appearance)).pages[0]
    empty = load_file(make_form_pdf("", appearance=appearance)).pages[0]
    # The ten characters cover thousands of pixels; an empty field covers none, so what is
    # counted is the value and no border of the field.
    assert dark_pixels_in_the_field(filled) > 1000
    assert dark_pixels_in_the_field(empty) == 0


def test_the_pdfium_build_has_no_script_engine_and_no_xfa():
    # A PDF form can carry scripts. The locked build of PDFium has no engine to run one (V8)
    # and no XFA, so starting the form layer runs nothing from a file. A build with either
    # must be looked at again before it is taken: this fails when the build changes.
    assert not {"V8", "XFA"} & set(pypdfium2.PDFIUM_INFO.flags)


def test_a_dynamic_xfa_form_is_refused():
    # Its pages exist only in its XFA entry, which this PDFium cannot lay out; the PDF itself
    # holds a placeholder page.
    data = make_form_pdf("INV-778899", appearance=True, xfa=True, needs_rendering=True)
    with pytest.raises(UnreadableFile, match="dynamic XFA form") as caught:
        load_file(data)
    assert "INV" not in str(caught.value) and caught.value.__context__ is None


def test_a_form_with_an_xfa_entry_beside_its_fields_is_drawn_from_its_fields():
    page = load_file(make_form_pdf("INV-778899", appearance=False, xfa=True)).pages[0]
    assert dark_pixels_in_the_field(page) > 1000


# Pillow's loggers, which write an image file's own tags at DEBUG.


@pytest.mark.parametrize(
    ("at_debug", "named"),
    [
        ("PIL", ["'PIL'"]),
        ("PIL.TiffImagePlugin", ["'PIL.TiffImagePlugin'"]),
        ("PIL.PngImagePlugin", ["'PIL.PngImagePlugin'"]),
        ("", ["'PIL'"]),
    ],
    ids=["pillow", "tags", "png chunks", "root"],
)
def test_an_image_is_not_loaded_while_pillow_would_log_its_tags(caplog, at_debug, named):
    caplog.set_level(logging.DEBUG, logger=at_debug or None)
    with pytest.raises(LoggerAtDebug) as caught:
        load_file(make_image("TIFF"))
    message = str(caught.value)
    # It names each logger to quiet, and no child that only inherits its level.
    assert re.findall(r"'PIL[^']*'", message.split(";")[0]) == named
    assert "DEBUG" in message and f"logging.getLogger({named[0]}).setLevel" in message
    assert caught.value.__context__ is None


def test_a_child_logger_set_to_debug_itself_is_named_beside_its_parent(caplog):
    caplog.set_level(logging.DEBUG, logger="PIL")
    caplog.set_level(logging.DEBUG, logger="PIL.TiffImagePlugin")
    with pytest.raises(LoggerAtDebug, match="'PIL' and 'PIL.TiffImagePlugin'"):
        load_file(make_image("PNG"))


def test_with_pillows_logger_above_debug_an_image_loads_under_a_debug_root(caplog):
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.INFO, logger="PIL")
    assert len(load_file(make_image("TIFF")).pages) == 1


def test_a_pdf_loads_whatever_pillows_loggers_are_set_to(caplog):
    # PDFium draws a PDF's pages. Pillow only encodes them, and logs nothing of the file.
    caplog.set_level(logging.DEBUG, logger="PIL")
    assert len(load_file(make_pdf([(850, 1100)])).pages) == 1


# Ink: how much of a page is written on, which checks a page the sort calls blank.

LETTER = (1688, 2184)  # a US Letter page as the library draws it
TEXT = ImageFont.load_default(size=28)  # about 10 point type at 200 dots per inch


def loaded(image):
    """A page drawn by the test, as the library loads it."""
    out = io.BytesIO()
    image.save(out, format="PNG")
    return load_file(out.getvalue()).pages[0]


def ink_as_loaded(image):
    return loaded(image).ink


def test_a_white_page_with_a_fax_header_line_at_its_top_and_foot_has_no_ink():
    page = Image.new("L", LETTER, 255)
    draw = ImageDraw.Draw(page)
    draw.text((40, 30), "11/16/2026 09:14  INVENTED CLINIC  PAGE 2/3", fill=0, font=TEXT)
    draw.text((40, 2130), "FAX 303-555-0101  INVENTED CLINIC", fill=0, font=TEXT)
    assert ink_as_loaded(page) == 0


def test_one_line_of_text_mid_page_is_more_ink_than_a_blank_page_may_have():
    page = Image.new("L", LETTER, 255)
    line = "Member ID: INV-778899    Date of birth: 01/02/2019"
    ImageDraw.Draw(page).text((200, 1000), line, fill=0, font=TEXT)
    assert ink_as_loaded(page) > MOST_INK_ON_A_BLANK_PAGE


def test_even_grey_paper_with_no_mark_has_no_ink():
    # A dark scan of an empty page: the paper is its own measure, whatever its shade.
    assert ink_as_loaded(Image.new("L", LETTER, 128)) == 0


def test_a_faint_grey_line_on_light_paper_counts_as_ink():
    page = Image.new("L", LETTER, 230)
    ImageDraw.Draw(page).rectangle((200, 1000, 1499, 1003), fill=150)
    body = LETTER[0] * (LETTER[1] - 2 * round(LETTER[1] * HEADER_BAND))
    assert ink_as_loaded(page) == pytest.approx(1300 * 4 / body)


@pytest.mark.parametrize(("darker_by", "counts"), [(64, False), (65, True)])
def test_a_mark_is_ink_only_when_more_than_64_levels_darker_than_the_paper(darker_by, counts):
    page = Image.new("L", (1000, 1000), 200)
    ImageDraw.Draw(page).rectangle((100, 500, 899, 509), fill=200 - darker_by)
    assert (ink_as_loaded(page) > 0) is counts


def test_a_turned_page_keeps_the_ink_of_the_page_as_first_drawn():
    page = Image.new("L", LETTER, 255)
    ImageDraw.Draw(page).rectangle((30, 300, 60, 1800), fill=0)
    drawn = loaded(page)
    assert drawn.ink > 0 and drawn.turned(90).ink == drawn.ink


# Image files, and what identifies a file.

FORMATS = [
    ("PNG", "image/png"),
    ("JPEG", "image/jpeg"),
    ("TIFF", "image/tiff"),
    ("GIF", "image/gif"),
    ("BMP", "image/bmp"),
    ("WEBP", "image/webp"),
]


def dark_box(page):
    """The box around a page's dark pixels, as (left, top, right, bottom)."""
    with Image.open(io.BytesIO(page.png)) as image:
        return ImageOps.invert(image.convert("L")).point(lambda v: 255 if v > 128 else 0).getbbox()


@pytest.mark.parametrize(("image_format", "media_type"), FORMATS, ids=[f for f, _ in FORMATS])
def test_each_image_format_loads_with_its_media_type(image_format, media_type):
    loaded = load_file(make_image(image_format, (200, 100)))
    assert loaded.media_type == media_type
    assert [page.number for page in loaded.pages] == [1]
    page = loaded.pages[0]
    assert page.png[:8] == b"\x89PNG\r\n\x1a\n"
    assert (page.width, page.height) == (200, 100)
    with Image.open(io.BytesIO(page.png)) as image:
        assert image.mode == "L"


def test_a_pdf_loads_with_its_media_type():
    loaded = load_file(make_pdf([(850, 1100)] * 2))
    assert loaded.media_type == "application/pdf"
    assert [page.number for page in loaded.pages] == [1, 2]


def test_a_pdf_is_known_by_its_mark_anywhere_in_the_first_kilobyte():
    loaded = load_file(b"\n" * 1000 + make_pdf([(850, 1100)]))
    assert loaded.media_type == "application/pdf"


def test_every_frame_of_a_tiff_is_a_page_in_order():
    loaded = load_file(make_image("TIFF", (200, 100), frames=3))
    assert [page.number for page in loaded.pages] == [1, 2, 3]


def test_a_gif_gives_only_its_first_frame():
    assert len(load_file(make_image("GIF", (200, 100), frames=3)).pages) == 1


def test_an_image_is_turned_as_its_exif_orientation_says():
    # Orientation 6: the stored image is shown turned a quarter clockwise.
    page = load_file(make_image("PNG", (200, 100), mark=True, orientation=6)).pages[0]
    assert (page.width, page.height) == (100, 200)
    _, _, right, bottom = dark_box(page)
    assert right > page.width * 3 / 4 and bottom < page.height / 4


def test_transparency_becomes_white_not_black():
    clear = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    out = io.BytesIO()
    clear.save(out, format="PNG")
    assert dark_box(load_file(out.getvalue()).pages[0]) is None


def test_a_transparent_palette_colour_becomes_white():
    image = Image.new("P", (200, 100), 0)
    image.putpalette([0, 0, 0, 255, 255, 255])
    out = io.BytesIO()
    image.save(out, format="GIF", transparency=0)
    assert dark_box(load_file(out.getvalue()).pages[0]) is None


def test_what_a_file_is_comes_from_its_content_not_its_name(tmp_path):
    path = tmp_path / "fax.pdf"
    path.write_bytes(make_image("PNG"))
    assert load_file(path).media_type == "image/png"


def test_a_file_that_is_neither_a_pdf_nor_an_image_is_refused_naming_the_formats():
    with pytest.raises(UnreadableFile) as caught:
        load_file(b"Jane Roe 123-45-6789 is not an image")
    message = str(caught.value)
    assert "Jane" not in message and "123-45" not in message
    assert all(name in message for name in ("PDF", "PNG", "JPEG", "TIFF", "GIF", "BMP", "WebP"))
    assert caught.value.__context__ is None


@pytest.mark.parametrize("image_format", ["PPM", "ICO", "PCX"])
def test_an_image_format_outside_the_list_is_refused(image_format):
    with pytest.raises(UnreadableFile) as caught:
        load_file(make_image(image_format, (64, 64)))
    assert "WebP" in str(caught.value) and caught.value.__context__ is None


def test_a_broken_image_is_refused_without_quoting_it():
    data = make_image("PNG", (200, 100))
    with pytest.raises(UnreadableFile) as caught:
        load_file(data[: len(data) // 2])
    assert caught.value.__context__ is None


def test_a_huge_frame_is_refused_before_its_pixels_are_decoded():
    # The header claims 42 million pixels; the pixels are not there, so a decode would fail
    # with a different message.
    with pytest.raises(UnreadableFile, match="too large") as caught:
        load_file(png_claiming_size(7000, 6000))
    assert caught.value.__context__ is None


def test_more_frames_than_the_limit_is_an_error_not_a_cut():
    with pytest.raises(TooManyPages) as caught:
        load_file(make_image("TIFF", (50, 50), frames=4), max_pages=3)
    assert caught.value.limit == 3
    assert str(caught.value) == "the file has more than 3 pages"


def test_pillows_decompression_bomb_error_becomes_unreadable_file(monkeypatch):
    # Pillow refuses an image over twice its pixel limit.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(UnreadableFile) as caught:
        load_file(make_image("PNG", (300, 1)))
    assert caught.value.__context__ is None


def test_an_image_pillow_only_warns_about_is_refused_by_the_librarys_own_limit(monkeypatch):
    # Pillow's warning limit is far above the library's, so an image it warns about is over
    # the library's limit too. The warning carries a pixel count, never the file.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    monkeypatch.setattr(pages, "MAX_PAGE_PIXELS", 100)
    with (
        pytest.warns(Image.DecompressionBombWarning),
        pytest.raises(UnreadableFile, match="too large") as caught,
    ):
        load_file(make_image("PNG", (150, 1)))
    assert caught.value.__context__ is None


def test_the_librarys_pixel_limit_is_below_pillows_warning_limit():
    assert pages.MAX_PAGE_PIXELS < Image.MAX_IMAGE_PIXELS


def test_a_pdf_mark_past_the_first_kilobyte_does_not_make_a_pdf():
    with pytest.raises(UnreadableFile, match="neither a PDF"):
        load_file(b"\n" * 1024 + make_pdf([(850, 1100)]))


def test_a_page_drawn_at_the_scale_chosen_never_comes_out_over_the_limits():
    # PDFium rounds each side up. Sizes in points whose 200 dpi size sits just over a limit,
    # or on a whole pixel, are where rounding could add a pixel.
    document = pypdfium2.PdfDocument.new()
    sizes = [(612, 792), (612, 1008), (595.28, 841.89), (927.36, 927.36), (1, 2000)]
    sizes += [(w + 0.0001, h) for w, h in sizes] + [(h, w) for w, h in sizes]
    rng = random.Random(3)
    sizes += [(rng.uniform(50, 3000), rng.uniform(50, 3000)) for _ in range(60)]
    for width, height in sizes:
        document.new_page(width, height)
    out = io.BytesIO()
    document.save(out)
    assert all(within_limits(page) for page in load_file(out.getvalue(), max_pages=100).pages)


@pytest.mark.parametrize(
    ("mode", "image_format"), [("I;16", "PNG"), ("F", "TIFF")], ids=["16-bit", "float"]
)
def test_an_image_that_is_not_eight_bit_is_refused(mode, image_format):
    with pytest.raises(UnreadableFile) as caught:
        load_file(make_image(image_format, (50, 50), mode=mode))
    assert caught.value.__context__ is None


def test_the_digest_and_size_are_of_the_bytes_given(tmp_path):
    data = make_pdf([(850, 1100)])
    path = tmp_path / "fax.pdf"
    path.write_bytes(data)
    with path.open("rb") as open_file:
        loaded = [
            load_file(data),
            load_file(bytearray(data)),
            load_file(path),
            load_file(open_file),
        ]
    assert {(f.sha256, f.size) for f in loaded} == {(hashlib.sha256(data).hexdigest(), len(data))}


def test_a_page_carries_the_digest_of_its_png_and_a_turned_page_its_own():
    page = load_file(make_image("PNG", (200, 100), mark=True)).pages[0]
    assert page.sha256 == hashlib.sha256(page.png).hexdigest()
    turned = page.turned(90)
    assert turned.sha256 == hashlib.sha256(turned.png).hexdigest() != page.sha256


def test_a_loaded_file_prints_no_bytes():
    loaded = load_file(make_image("PNG"))
    shown = repr(loaded) + str(loaded)
    assert "x89" not in shown and "PNG\\r" not in shown
    assert "image/png" in shown


def test_an_image_open_in_text_mode_is_still_refused(tmp_path):
    path = tmp_path / "fax.png"
    path.write_bytes(make_image("PNG"))
    with path.open(encoding="utf-8") as text_file, pytest.raises(UnreadableFile) as caught:
        load_file(text_file)
    assert "binary" in str(caught.value) and caught.value.__context__ is None


# One resize at most, none for a PDF.


def test_an_image_costs_one_visual_token_per_28_pixel_square():
    assert visual_tokens(28, 28) == 1
    assert visual_tokens(29, 28) == 2
    assert visual_tokens(2576, 1449) == 92 * 52 == 4784
    assert visual_tokens(1700, 2200) == 61 * 79 == 4819


def test_the_fitted_size_matches_the_documentations_examples():
    # From Anthropic's vision documentation: 3840 by 2160 becomes 2576 by 1449.
    assert fitted_size(3840, 2160) == (2576, 1449)
    assert fitted_size(2160, 3840) == (1449, 2576)
    # A US Letter page at 200 dpi is 4819 tokens, just over the limit.
    assert fitted_size(1700, 2200) == (1688, 2184)


def test_a_size_that_fits_is_kept_and_none_is_enlarged():
    assert fitted_size(1000, 1000) == (1000, 1000)
    assert fitted_size(200, 100) == (200, 100)


def test_a_very_long_image_is_held_by_the_edge_limit():
    width, height = fitted_size(10000, 500)
    assert width == 2576 and visual_tokens(width, height) <= MAX_VISUAL_TOKENS


@pytest.mark.parametrize(
    "size",
    [(1700, 2200), (1700, 2800), (2200, 1700), (3400, 4400), (850, 1100), (1653, 2339)],
    ids=["letter", "legal", "letter-wide", "double-letter", "half-letter", "a4"],
)
def test_pdf_pages_are_drawn_within_both_limits_and_never_resized(monkeypatch, size):
    resizes = []
    resize = Image.Image.resize

    def counted(self, *args, **kwargs):
        resizes.append(args)
        return resize(self, *args, **kwargs)

    data = make_pdf([size])
    monkeypatch.setattr(Image.Image, "resize", counted)
    page = load_file(data).pages[0]
    assert within_limits(page)
    assert resizes == []


def test_a_letter_page_is_drawn_at_its_fitted_size():
    page = load_file(make_pdf([(1700, 2200)])).pages[0]
    assert (page.width, page.height) == (1688, 2184)


def test_a_legal_page_is_drawn_at_its_fitted_size():
    page = load_file(make_pdf([(1700, 2800)])).pages[0]
    assert (page.width, page.height) == fitted_size(1700, 2800) == (1496, 2464)


def test_a_small_pdf_page_is_drawn_at_200_dpi():
    page = load_file(make_pdf([(850, 1100)])).pages[0]
    assert (page.width, page.height) == (850, 1100)


def test_an_image_over_the_limits_is_resized_once_to_its_fitted_size():
    page = load_file(make_image("PNG", (3840, 2160))).pages[0]
    assert (page.width, page.height) == (2576, 1449)


def test_an_image_within_the_limits_keeps_its_size():
    page = load_file(make_image("PNG", (1688, 2184))).pages[0]
    assert (page.width, page.height) == (1688, 2184)


def test_a_turned_page_stays_within_both_limits():
    page = load_file(make_pdf([(1700, 2200)])).pages[0]
    assert within_limits(page.turned(90))


# Hostile and unusual image files.


def test_a_jpeg_that_pillow_opens_as_mpo_loads_as_a_jpeg_of_one_page():
    # A Multi-Picture JPEG, as many phones and cameras write: two pictures in one file.
    first, second = Image.new("L", (200, 100), 255), Image.new("L", (300, 150), 0)
    out = io.BytesIO()
    first.save(out, format="MPO", save_all=True, append_images=[second])
    with Image.open(io.BytesIO(out.getvalue())) as opened:
        assert opened.format == "MPO"
    loaded = load_file(out.getvalue())
    assert loaded.media_type == "image/jpeg"
    assert [(page.number, page.width, page.height) for page in loaded.pages] == [(1, 200, 100)]


def test_a_format_pillow_reports_but_the_library_does_not_know_is_refused(monkeypatch):
    monkeypatch.setattr(TiffImagePlugin.TiffImageFile, "format", "INVENTED")
    with pytest.raises(UnreadableFile, match="WebP") as caught:
        load_file(make_image("TIFF"))
    assert caught.value.__context__ is None


def test_a_tiff_with_far_more_frames_than_the_limit_is_refused_after_few_frames(monkeypatch):
    visited = []
    seek = TiffImagePlugin.TiffImageFile._seek

    def counted(self, frame):
        visited.append(frame)
        return seek(self, frame)

    data = make_image("TIFF", (1, 1), frames=500)
    monkeypatch.setattr(TiffImagePlugin.TiffImageFile, "_seek", counted)
    with pytest.raises(TooManyPages) as caught:
        load_file(data, max_pages=3)
    # Counting stopped one frame past the limit, so the message names no count of frames.
    assert str(caught.value) == "the file has more than 3 pages"
    assert max(visited) <= 3

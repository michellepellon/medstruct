# Builds invented image files in memory for tests: PNG, JPEG, TIFF, GIF, BMP and WebP.
# Each image is white with an optional black square marking its top left corner.
import io
import struct
import zlib

from PIL import Image, ImageDraw


def make_image(
    image_format: str,
    size: tuple[int, int] = (200, 100),
    *,
    mode: str = "L",
    frames: int = 1,
    mark: bool = False,
    orientation: int | None = None,
    **save: object,
) -> bytes:
    """Return an image file of `frames` white frames of one size, in `mode`.

    `mark` draws a black square in the top left corner of each frame. `orientation` stores
    that EXIF orientation tag. Other keywords go to Pillow's `save`.
    """
    white = {"1": 1, "L": 255, "RGB": (255, 255, 255), "RGBA": (255, 255, 255, 255)}
    images = []
    for _ in range(frames):
        image = Image.new(mode, size, white.get(mode, 255))
        if mark:
            ImageDraw.Draw(image).rectangle((0, 0, size[0] // 5, size[1] // 5), fill=0)
        images.append(image)
    if orientation is not None:
        exif = Image.Exif()
        exif[0x0112] = orientation
        save["exif"] = exif.tobytes()
    if frames > 1:
        save.update(save_all=True, append_images=images[1:])
    out = io.BytesIO()
    images[0].save(out, format=image_format, **save)
    return out.getvalue()


def png_claiming_size(width: int, height: int) -> bytes:
    """A PNG whose header claims this size but whose pixels are those of a 1 by 1 image.

    Decoding it fails, so a loader that refuses it as too large did so before decoding.
    """
    data = bytearray(make_image("PNG", (1, 1)))
    # The header chunk: 4 bytes of length, 4 of type, 13 of data, 4 of checksum.
    start = 8 + 4
    header = bytearray(data[start : start + 4 + 13])
    header[4:12] = struct.pack(">II", width, height)
    data[start : start + 17] = header
    data[start + 17 : start + 21] = struct.pack(">I", zlib.crc32(header))
    return bytes(data)

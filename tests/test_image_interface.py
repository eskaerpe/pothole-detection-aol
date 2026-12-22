import pytest

from app.contracts import Frame
from app.detector import ImageFrame


def test_image_frame_requires_packed_rgb_pixels():
    frame = Frame(2, 1, 0, 0)
    image = ImageFrame(frame, bytes([0, 1, 2, 3, 4, 5]))
    assert image.metadata == frame
    assert image.rgb == bytes([0, 1, 2, 3, 4, 5])
    for bad in (b'', b'12345', b'1234567', bytearray(6), None):
        with pytest.raises(ValueError):
            ImageFrame(frame, bad)
    with pytest.raises(ValueError):
        ImageFrame(None, bytes(6))

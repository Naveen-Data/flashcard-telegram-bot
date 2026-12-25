import io
from unittest.mock import MagicMock

import pytest
from PIL import Image

from studybot.card_images import ImageError, MAX_BYTES, normalize_image, render_flowchart, smaller_webp, telegram_photo
from studybot import card_media
from studybot.review import card_payload


def image_bytes(fmt="PNG"):
    out = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(out, fmt)
    return out.getvalue()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_normalize_raster(fmt):
    data = normalize_image(image_bytes(fmt))
    with Image.open(io.BytesIO(data)) as image:
        assert image.format in ("PNG", "WEBP")
        assert image.size == (32, 32)


@pytest.mark.parametrize("data", [b"", b"<svg/>", b"x" * (MAX_BYTES + 1)])
def test_reject_invalid_upload(data):
    with pytest.raises(ImageError):
        normalize_image(data)


def test_render_flowchart():
    data = render_flowchart("flowchart TD\n A[Client] -->|request| B{Cache hit}\n B --> C[Database]")
    with Image.open(io.BytesIO(data)) as image:
        assert image.format in ("PNG", "WEBP")
        assert image.width > 300


@pytest.mark.parametrize("source", [
    "sequenceDiagram\n A->>B: hello",
    "flowchart TD\n A --> B:::style",
    "flowchart TD\n A -- text --> B",
    "flowchart TD\n " + "\n".join(f"N{i}" for i in range(17)),
])
def test_reject_unsupported_diagrams(source):
    with pytest.raises(ImageError):
        render_flowchart(source)


def test_payload_does_not_expose_storage_key():
    payload = card_payload({"id": 4, "question": "Q", "answer": "A"}, [
        {"id": 7, "object_key": "card-images/secret.png", "placement": "answer", "alt": "Flow"}
    ])
    assert payload["images"][0]["url"] == "/api/cards/4/images/7"
    assert payload["images"][0]["placement"] == "answer"
    assert "card-images/" not in str(payload)


def test_attach_checks_ownership_before_upload(monkeypatch):
    monkeypatch.setattr(card_media.db, "get_card", lambda uid, cid: None)
    upload = MagicMock()
    monkeypatch.setattr(card_media, "put_image", upload)
    with pytest.raises(LookupError):
        card_media.attach(1, 2, image_bytes())
    upload.assert_not_called()


def test_attach_rejects_bad_placement():
    with pytest.raises(ImageError):
        card_media.attach(1, 2, image_bytes(), "elsewhere")


def test_large_decoded_photo_is_resized_below_storage_limit():
    import random
    pixels = random.Random(42).randbytes(1800 * 1800 * 3)
    image = Image.frombytes("RGB", (1800, 1800), pixels)
    source = io.BytesIO()
    image.save(source, "JPEG", quality=45)
    assert source.tell() < MAX_BYTES
    normalized = normalize_image(source.getvalue())
    assert len(normalized) <= MAX_BYTES
    with Image.open(io.BytesIO(normalized)) as result:
        assert 0 < result.width <= 1800



def test_lossless_webp_candidate_preserves_pixels_and_alpha():
    source = io.BytesIO()
    original = Image.new("RGBA", (512, 256), (255, 0, 255, 0))
    original.paste((11, 22, 33, 255), (20, 20, 80, 80))
    original.save(source, "PNG")
    optimized = smaller_webp(source.getvalue())
    assert optimized is not None
    assert len(optimized) < source.tell()
    with Image.open(io.BytesIO(optimized)) as result:
        assert result.format == "WEBP"
        assert result.tobytes() == original.tobytes()
    with Image.open(io.BytesIO(telegram_photo(optimized))) as result:
        assert result.format == "PNG"
        assert result.tobytes() == original.tobytes()

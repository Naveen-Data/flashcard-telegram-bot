"""Private card images and a deliberately limited Mermaid flowchart renderer."""
import io
import math
import os
import re
import uuid
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError, features

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 16_000_000


class ImageError(ValueError):
    pass


def _encode(image: Image.Image, format: str, **options) -> bytes:
    # Metadata is unnecessary for study cards. Clear it before either encoder runs.
    image.info.clear()
    output = io.BytesIO()
    image.save(output, format, **options)
    return output.getvalue()


def _compact_raster(image: Image.Image) -> bytes:
    png = _encode(image, "PNG")
    if not features.check("webp"):
        return png
    webp = _encode(image, "WEBP", lossless=True, exact=True, method=4)
    return webp if len(webp) < len(png) else png


def smaller_webp(data: bytes) -> bytes | None:
    """Losslessly convert a legacy PNG only when the object would shrink."""
    if not features.check("webp"):
        raise RuntimeError("Pillow was built without WebP support")
    if image_media_type(data) != "image/png":
        return None
    with Image.open(io.BytesIO(data)) as image:
        mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
        result = _encode(image.convert(mode), "WEBP", lossless=True, exact=True, method=4)
    return result if len(result) < len(data) else None


def image_media_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise ImageError("Unsupported stored image")


def telegram_photo(data: bytes) -> bytes:
    """Keep PNG compatibility for Telegram's sendPhoto path."""
    if image_media_type(data) == "image/png":
        return data
    with Image.open(io.BytesIO(data)) as image:
        return _fit_storage_limit(image, lambda raster: _encode(raster, "PNG"))


def _fit_storage_limit(image, encode) -> bytes:
    for _ in range(16):
        output = encode(image)
        if len(output) <= MAX_BYTES:
            return output
        image.thumbnail((max(1, int(image.width * .8)), max(1, int(image.height * .8))))
    raise ImageError("Image could not be resized below 5 MiB")


def normalize_image(data: bytes) -> bytes:
    """Decode and re-encode raster uploads; never serve untrusted SVG or metadata."""
    if not data or len(data) > MAX_BYTES:
        raise ImageError("Image must be between 1 byte and 5 MiB")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {"PNG", "JPEG", "WEBP"}:
                raise ImageError("Only PNG, JPEG and WebP images are supported")
            if image.width * image.height > 40_000_000 or max(image.size) > 12000:
                raise ImageError("Image dimensions exceed the limit")
            image.load()
            mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
            image = ImageOps.exif_transpose(image).convert(mode)
            image.thumbnail((4096, 4096))
            while image.width * image.height > MAX_PIXELS:
                image.thumbnail((int(image.width * .9), int(image.height * .9)))
            return _fit_storage_limit(image, _compact_raster)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ImageError("Invalid image. Use PNG, JPEG or WebP") from exc


def render_flowchart(source: str) -> bytes:
    """Render flowchart/graph TD, TB or LR with simple nodes and --> edges.

    Supports A[Label], A(Label), A{Label}, and -->|label|. Rejects other
    syntax instead of silently producing an incomplete diagram.
    """
    if not isinstance(source, str) or len(source) > 4000:
        raise ImageError("Diagram must be a string of at most 4000 characters")
    lines = [s.strip() for s in re.split(r"[;\n]", source.strip()) if s.strip() and not s.strip().startswith("%%")]
    if not lines or not re.fullmatch(r"(?:flowchart|graph)\s+(TD|TB|LR)", lines[0]):
        raise ImageError("Use a flowchart or graph with TD, TB or LR direction")
    horizontal = lines[0].endswith("LR")
    nodes, edges = {}, []
    node_pattern = re.compile(r"([A-Za-z][A-Za-z0-9_]*)(?:\[([^\]\n]+)\]|\(([^)\n]+)\)|\{([^}\n]+)\})?")

    def node_at(line, pos):
        match = node_pattern.match(line, pos)
        if not match:
            raise ImageError("Unsupported Mermaid node syntax")
        name = match.group(1)
        label = next((v for v in match.groups()[1:] if v is not None), None)
        if label:
            label = label.strip().strip('"')
            if len(label) > 48:
                raise ImageError("Node labels must be at most 48 characters")
            nodes[name] = (label, "diamond" if match.group(4) else "box")
        else:
            nodes.setdefault(name, (name, "box"))
        return name, match.end()

    for line in lines[1:]:
        current, pos = node_at(line, 0)
        while pos < len(line):
            arrow = re.match(r"\s*-->\s*(?:\|([^|\n]{1,32})\|\s*)?", line[pos:])
            if not arrow:
                raise ImageError("Only --> edges and optional |labels| are supported")
            pos += arrow.end()
            target, pos = node_at(line, pos)
            edges.append((current, target, arrow.group(1) or ""))
            current = target
        if len(nodes) > 16 or len(edges) > 24:
            raise ImageError("Diagram is limited to 16 nodes and 24 edges")
    if not nodes:
        raise ImageError("Diagram must contain nodes")

    # Breadth-first ranks also handle cycles without hanging.
    incoming = {b for _, b, _ in edges}
    roots = [n for n in nodes if n not in incoming] or [next(iter(nodes))]
    ranks = {n: 0 for n in roots}
    queue = list(roots)
    for n in queue:
        for a, b, _ in edges:
            if a == n and b not in ranks:
                ranks[b] = ranks[n] + 1
                queue.append(b)
    for n in nodes:
        if n not in ranks:
            ranks[n] = max(ranks.values()) + 1
    groups = [[n for n in nodes if ranks[n] == r] for r in range(max(ranks.values()) + 1)]
    groups = [g for g in groups if g]
    width, height = 184, 66
    dx, dy = (260, 112) if horizontal else (220, 120)
    cols, rows = (len(groups), max(map(len, groups))) if horizontal else (max(map(len, groups)), len(groups))
    canvas = Image.new("RGB", (max(320, cols * dx + 40), max(150, rows * dy + 40)), "#f8fafc")
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=15)
    positions = {}
    for r, group in enumerate(groups):
        for i, n in enumerate(group):
            x, y = (r * dx + 24, i * dy + 24) if horizontal else (i * dx + 24, r * dy + 24)
            positions[n] = (x, y)
    for a, b, label in edges:
        ax, ay = positions[a]
        bx, by = positions[b]
        if horizontal:
            start, end = (ax + width, ay + height // 2), (bx, by + height // 2)
        else:
            start, end = (ax + width // 2, ay + height), (bx + width // 2, by)
        draw.line([start, end], fill="#475569", width=3)
        angle = math.atan2(end[1] - start[1], end[0] - start[0])
        points = [end] + [(end[0] - 12 * math.cos(angle + t), end[1] - 12 * math.sin(angle + t)) for t in (-0.5, 0.5)]
        draw.polygon(points, fill="#475569")
        if label:
            draw.text(((start[0] + end[0]) / 2 + 4, (start[1] + end[1]) / 2), label, font=font, fill="#334155")
    for n, (x, y) in positions.items():
        label, shape = nodes[n]
        if shape == "diamond":
            draw.polygon([(x + width // 2, y), (x + width, y + height // 2), (x + width // 2, y + height), (x, y + height // 2)], fill="#dbeafe", outline="#2563eb")
        else:
            draw.rounded_rectangle((x, y, x + width, y + height), radius=10, fill="#dbeafe", outline="#2563eb", width=2)
        # The default bitmap font does not support all Unicode characters.
        label = label.encode("latin-1", "replace").decode("latin-1")
        words, lines_out, line = label.split(), [], ""
        for word in words:
            candidate = (line + " " + word).strip()
            if draw.textlength(candidate, font=font) > 150 and line:
                lines_out.append(line)
                line = word
            else:
                line = candidate
        lines_out.append(line)
        draw.multiline_text((x + width / 2, y + height / 2), "\n".join(lines_out[:3]), font=font, fill="#172554", anchor="mm", align="center")
    return _compact_raster(canvas)


@lru_cache(maxsize=1)
def storage_client():
    import boto3
    from botocore.config import Config
    endpoint = os.environ.get("CARD_IMAGE_S3_ENDPOINT")
    bucket = os.environ.get("CARD_IMAGE_BUCKET")
    if not endpoint or not bucket:
        raise RuntimeError("Card image storage is not configured")
    access = os.environ.get("CARD_IMAGE_ACCESS_KEY")
    secret = os.environ.get("CARD_IMAGE_SECRET_KEY")
    if bool(access) != bool(secret):
        raise RuntimeError("Both card image storage credentials are required")
    credentials = {"aws_access_key_id": access, "aws_secret_access_key": secret} if access else {}
    return boto3.client(
        "s3", **credentials, endpoint_url=endpoint, region_name=os.environ.get("CARD_IMAGE_REGION") or "us-east-1",
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    ), bucket


def put_image(data: bytes) -> str:
    client, bucket = storage_client()
    content_type = image_media_type(data)
    extension = content_type.split("/", 1)[1]
    key = f"card-images/{uuid.uuid4().hex}.{extension}"
    client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)
    return key


def get_image(key: str) -> bytes:
    client, bucket = storage_client()
    response = client.get_object(Bucket=bucket, Key=key)
    with response["Body"] as body:
        return body.read()


def delete_image(key: str) -> None:
    client, bucket = storage_client()
    client.delete_object(Bucket=bucket, Key=key)

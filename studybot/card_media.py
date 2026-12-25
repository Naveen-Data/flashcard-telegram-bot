"""Ownership-scoped, ordered card image attachments."""
import logging

from sqlalchemy import text
from studybot import db
from studybot.card_images import ImageError, delete_image, get_image, put_image, telegram_photo

logger = logging.getLogger(__name__)
MAX_IMAGES = 20


def discard(key):
    if key:
        try:
            delete_image(key)
        except Exception:
            logger.exception("Could not remove unused card image")


def list_for_cards(user_id: int, card_ids: list[int]) -> dict[int, list[dict]]:
    result = {card_id: [] for card_id in card_ids}
    if not card_ids:
        return result
    with db.get_connection() as conn:
        rows = conn.execute(text(
            "SELECT i.* FROM card_images i JOIN cards c ON c.id=i.card_id "
            "WHERE c.user_id=:uid AND c.id = ANY(:ids) ORDER BY i.id"
        ), {"uid": user_id, "ids": card_ids}).mappings()
        for row in rows:
            result[row["card_id"]].append(dict(row))
    return result


def _lock_card(conn, user_id, card_id):
    row = conn.execute(text("SELECT id FROM cards WHERE id=:id AND user_id=:uid FOR UPDATE"),
                       {"id": card_id, "uid": user_id}).first()
    if row is None:
        raise LookupError("Card not found")


def _image(conn, card_id, image_id=None):
    query = "SELECT * FROM card_images WHERE card_id=:id"
    params = {"id": card_id}
    if image_id is not None:
        query += " AND id=:image_id"
        params["image_id"] = image_id
    return conn.execute(text(query + " ORDER BY id LIMIT 1"), params).mappings().first()


def attach(user_id: int, card_id: int, data: bytes, placement: str = "answer",
           alt: str = "", diagram: str | None = None, *, replace_first=False):
    if placement not in ("question", "answer") or not isinstance(alt, str) or len(alt) > 200:
        raise ImageError("Placement must be question or answer and alt text at most 200 characters")
    if db.get_card(user_id, card_id) is None:
        raise LookupError("Card not found")
    key = put_image(data)
    previous = None
    try:
        with db.get_connection() as conn:
            _lock_card(conn, user_id, card_id)
            first = _image(conn, card_id) if replace_first else None
            if first:
                previous = first["object_key"]
                image_id = first["id"]
                conn.execute(text(
                    "UPDATE card_images SET object_key=:key, placement=:placement, alt=:alt, "
                    "diagram=:diagram WHERE id=:image_id"
                ), {"key": key, "placement": placement, "alt": alt, "diagram": diagram, "image_id": image_id})
            else:
                count = conn.execute(text("SELECT count(*) FROM card_images WHERE card_id=:id"),
                                     {"id": card_id}).scalar_one()
                if count >= MAX_IMAGES:
                    raise ImageError(f"A card can have at most {MAX_IMAGES} images")
                image_id = conn.execute(text(
                    "INSERT INTO card_images (card_id, object_key, placement, alt, diagram) "
                    "VALUES (:id, :key, :placement, :alt, :diagram) RETURNING id"
                ), {"id": card_id, "key": key, "placement": placement, "alt": alt,
                    "diagram": diagram}).scalar_one()
            conn.execute(text("UPDATE cards SET image_file_id=NULL WHERE id=:id"), {"id": card_id})
    except Exception:
        discard(key)
        raise
    discard(previous)
    return image_id


def remove(user_id: int, card_id: int, image_id=None):
    with db.get_connection() as conn:
        _lock_card(conn, user_id, card_id)
        image = _image(conn, card_id, image_id)
        if image is None:
            raise LookupError("Image not found")
        conn.execute(text("DELETE FROM card_images WHERE id=:id"), {"id": image["id"]})
    discard(image["object_key"])


def read(user_id: int, card_id: int, image_id=None) -> bytes:
    images = list_for_cards(user_id, [card_id])[card_id]
    image = next((i for i in images if image_id is None or i["id"] == image_id), None)
    if image is None:
        raise LookupError("Image not found")
    return get_image(image["object_key"])


def read_for_telegram(user_id: int, card_id: int, image_id: int) -> bytes:
    return telegram_photo(read(user_id, card_id, image_id))


def update_details(user_id: int, card_id: int, placement: str, alt: str, image_id=None):
    if placement not in ("question", "answer") or not isinstance(alt, str) or len(alt) > 200:
        raise ImageError("Placement must be question or answer and alt text at most 200 characters")
    with db.get_connection() as conn:
        _lock_card(conn, user_id, card_id)
        image = _image(conn, card_id, image_id)
        if image is None:
            raise LookupError("Image not found")
        conn.execute(text("UPDATE card_images SET placement=:placement, alt=:alt WHERE id=:id"),
                     {"placement": placement, "alt": alt, "id": image["id"]})

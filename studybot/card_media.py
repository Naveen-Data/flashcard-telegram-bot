"""Ownership-scoped card image attachments."""
import logging
from sqlalchemy import text
from studybot import db
from studybot.card_images import ImageError, delete_image, get_image, put_image

logger = logging.getLogger(__name__)


def discard(key):
    if key:
        try:
            delete_image(key)
        except Exception:
            logger.exception("Could not remove unused card image")


def attach(user_id: int, card_id: int, png: bytes, placement: str = "answer",
           alt: str = "", diagram: str | None = None):
    if placement not in ("question", "answer") or len(alt) > 200:
        raise ImageError("Placement must be question or answer and alt text at most 200 characters")
    if db.get_card(user_id, card_id) is None:
        raise LookupError("Card not found")
    key = put_image(png)
    previous = None
    try:
        with db.get_connection() as conn:
            row = conn.execute(text(
                "SELECT image_object_key FROM cards WHERE id=:id AND user_id=:uid FOR UPDATE"
            ), {"id": card_id, "uid": user_id}).first()
            if row is None:
                raise LookupError("Card not found")
            previous = row[0]
            conn.execute(text(
                "UPDATE cards SET image_object_key=:key, image_placement=:placement, "
                "image_alt=:alt, image_diagram=:diagram, image_file_id=NULL WHERE id=:id AND user_id=:uid"
            ), {"key": key, "placement": placement, "alt": alt, "diagram": diagram,
                "id": card_id, "uid": user_id})
    except Exception:
        discard(key)
        raise
    discard(previous)


def remove(user_id: int, card_id: int):
    with db.get_connection() as conn:
        row = conn.execute(text(
            "SELECT image_object_key FROM cards WHERE id=:id AND user_id=:uid FOR UPDATE"
        ), {"id": card_id, "uid": user_id}).first()
        if row is None:
            raise LookupError("Card not found")
        conn.execute(text(
            "UPDATE cards SET image_object_key=NULL, image_placement=NULL, image_alt=NULL, "
            "image_diagram=NULL WHERE id=:id AND user_id=:uid"
        ), {"id": card_id, "uid": user_id})
    discard(row[0])


def read(user_id: int, card_id: int) -> bytes:
    card = db.get_card(user_id, card_id)
    if not card or not card.get("image_object_key"):
        raise LookupError("Image not found")
    return get_image(card["image_object_key"])


def update_details(user_id: int, card_id: int, placement: str, alt: str):
    if placement not in ("question", "answer") or len(alt) > 200:
        raise ImageError("Placement must be question or answer and alt text at most 200 characters")
    with db.get_connection() as conn:
        result = conn.execute(text(
            "UPDATE cards SET image_placement=:placement, image_alt=:alt "
            "WHERE id=:id AND user_id=:uid AND image_object_key IS NOT NULL"
        ), {"placement": placement, "alt": alt, "id": card_id, "uid": user_id})
        if not result.rowcount:
            raise LookupError("Image not found")

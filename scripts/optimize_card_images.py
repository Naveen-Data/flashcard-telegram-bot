"""Measure or apply a batch of lossless legacy image conversions."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from studybot.card_images import delete_image, get_image, put_image, smaller_webp  # noqa: E402
from studybot.db.connection import get_connection  # noqa: E402


def optimize_batch(after_id: int, limit: int, apply: bool) -> tuple[int, int, int]:
    with get_connection() as conn:
        rows = conn.execute(text(
            "SELECT id, object_key FROM card_images WHERE id > :after_id "
            "AND object_key LIKE '%.png' ORDER BY id LIMIT :limit"
        ), {"after_id": after_id, "limit": limit}).all()

    savings = 0
    for image_id, old_key in rows:
        original = get_image(old_key)
        candidate = smaller_webp(original)
        if candidate is None:
            continue
        if apply:
            new_key = put_image(candidate)
            with get_connection() as conn:
                updated = conn.execute(text(
                    "UPDATE card_images SET object_key=:new "
                    "WHERE id=:id AND object_key=:old"
                ), {"new": new_key, "id": image_id, "old": old_key}).rowcount
            if not updated:
                delete_image(new_key)
                continue
            print(f"Image {image_id}: {old_key} -> {new_key}", flush=True)
        savings += len(original) - len(candidate)

    return len(rows), savings, rows[-1][0] if rows else after_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Upload WebP copies and switch card references")
    parser.add_argument("--after-id", type=int, default=0)
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()
    if args.after_id < 0 or not 1 <= args.limit <= 1000:
        parser.error("Use a non-negative --after-id and --limit from 1 to 1000")
    scanned, savings, cursor = optimize_batch(args.after_id, args.limit, args.apply)
    label = "Saved in active objects" if args.apply else "Potential savings"
    print(f"Scanned {scanned} PNG attachments. {label}: {savings} bytes. Next --after-id {cursor}.")


if __name__ == "__main__":
    main()

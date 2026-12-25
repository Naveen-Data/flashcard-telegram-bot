"""Exercise the installed S3 SDK without contacting OCI."""
import io

from botocore.stub import Stubber

from studybot import card_images


def test_s3_image_round_trip(monkeypatch):
    monkeypatch.setenv("CARD_IMAGE_S3_ENDPOINT", "https://example.compat.objectstorage.example.com")
    monkeypatch.setenv("CARD_IMAGE_BUCKET", "test-bucket")
    monkeypatch.setenv("CARD_IMAGE_REGION", "ap-hyderabad-1")
    monkeypatch.setenv("CARD_IMAGE_ACCESS_KEY", "test-access")
    monkeypatch.setenv("CARD_IMAGE_SECRET_KEY", "test-secret")
    card_images.storage_client.cache_clear()
    try:
        client, bucket = card_images.storage_client()
        assert bucket == "test-bucket"
        with Stubber(client) as stub:
            stub.add_response("put_object", {})
            key = card_images.put_image(b"png bytes")
            stub.add_response("get_object", {"Body": io.BytesIO(b"png bytes")})
            assert card_images.get_image(key) == b"png bytes"
            stub.add_response("delete_object", {})
            card_images.delete_image(key)
            stub.assert_no_pending_responses()
    finally:
        card_images.storage_client.cache_clear()

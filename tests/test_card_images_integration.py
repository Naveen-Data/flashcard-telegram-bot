"""Run against a disposable migrated PostgreSQL database (PGHOST and related vars)."""
import asyncio
import base64
import io
import json
import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

pytestmark = pytest.mark.skipif(not os.environ.get("PGHOST"), reason="requires PostgreSQL")


@pytest.fixture
def setup_images(monkeypatch):
    from starlette.testclient import TestClient
    from studybot import db, card_media
    from studybot.mcp.server import build_app

    objects = {}
    def put(data):
        key = uuid.uuid4().hex + ".png"
        objects[key] = data
        return key
    monkeypatch.setattr(card_media, "put_image", put)
    monkeypatch.setattr(card_media, "get_image", objects.__getitem__)
    monkeypatch.setattr(card_media, "delete_image", lambda key: objects.pop(key, None))
    suffix = uuid.uuid4().hex
    uid, session = db.register_user("imagea" + suffix, "test-password-123")
    other, other_session = db.register_user("imageb" + suffix, "test-password-123")
    out = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(out, "PNG")
    with TestClient(build_app(host="0.0.0.0"), base_url="http://127.0.0.1") as client:
        yield SimpleNamespace(client=client, uid=uid, other=other, objects=objects,
                              auth={"Authorization": "Bearer " + session},
                              other_auth={"Authorization": "Bearer " + other_session},
                              png=out.getvalue())


def test_web_image_lifecycle(setup_images):
    from studybot import db
    s = setup_images
    card = db.add_card("Question", "Answer", s.uid)
    url = f"/api/cards/{card}/image"
    assert s.client.get(url).status_code == 401
    assert s.client.post(url, content=s.png, headers=s.other_auth).status_code == 404
    assert s.client.post(url, content=b"<svg/>", headers=s.auth).status_code == 400
    response = s.client.post(url + "?placement=answer&alt=Diagram", content=s.png, headers=s.auth)
    assert response.status_code == 200, response.text
    assert response.json()["image"]["placement"] == "answer"
    assert s.client.get(url, headers=s.other_auth).status_code == 404
    image = s.client.get(url, headers=s.auth)
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert image.headers["cache-control"] == "private, no-store"
    assert s.client.patch(url, json={"placement": "question", "alt": "Flow"}, headers=s.auth).status_code == 200
    assert s.client.patch(url, json={"placement": "bad"}, headers=s.auth).status_code == 400
    assert s.client.delete(url, headers=s.other_auth).status_code == 404
    assert s.client.delete(url, headers=s.auth).json()["image"] is None
    assert not s.objects
    assert s.client.get(url, headers=s.auth).status_code == 404


def test_mcp_and_telegram_images(setup_images):
    from studybot import db
    from studybot.bot.callbacks import send_next_card
    s = setup_images
    _, token = db.create_api_token(s.uid, "image test")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"}
    r = s.client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1"}}})
    assert r.status_code == 200
    headers["Mcp-Session-Id"] = r.headers["Mcp-Session-Id"]
    s.client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    def call(name, args):
        response = s.client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": args}})
        assert response.status_code == 200, response.text
        messages = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        result = (messages[-1] if messages else response.json())["result"]
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])

    result = call("add_card", {"question": "Cache?", "answer": "Lookup",
                              "diagram": "flowchart TD\n A[App] --> B[Cache]",
                              "image_placement": "question", "image_alt": "App to cache"})
    card = result["id"]
    from studybot import card_media
    assert card_media.list_for_cards(s.uid, [card])[card][0]["diagram"]
    assert call("attach_card_image", {"card_id": card, "image_base64": "invalid!"})["error"]
    attached = call("attach_card_image", {"card_id": card, "image_base64": base64.b64encode(s.png).decode(),
                                      "placement": "question"})
    assert attached["image_attached"]
    bot = SimpleNamespace(send_photo=AsyncMock(), send_message=AsyncMock())
    context = SimpleNamespace(chat_data={"review_queue": [card]}, bot=bot)
    asyncio.run(send_next_card(context, s.uid, 123))
    assert bot.send_photo.await_count == 2
    bot.send_message.assert_awaited_once()
    assert call("remove_card_image", {"card_id": card, "image_id": attached["image_id"]})["image_removed"]
    assert len(s.objects) == 1
    assert call("remove_card_image", {"card_id": card})["image_removed"]
    assert not s.objects
    assert db.delete_card(s.uid, card)


def test_failed_storage_rolls_back_new_card(setup_images, monkeypatch):
    from studybot import card_media, db
    from studybot.mcp import server
    s = setup_images
    monkeypatch.setattr(server, "_authed_user", lambda ctx: s.uid)
    def fail(_):
        raise RuntimeError("offline")
    monkeypatch.setattr(card_media, "put_image", fail)
    result = server.add_card("unique failed image", "A", diagram="flowchart TD\n A --> B")
    assert "error" in result
    assert not db.search_cards(s.uid, "unique failed image")


def test_multiple_images_and_ownership(setup_images):
    from studybot import db
    s = setup_images
    card = db.add_card("Q", "A", s.uid)
    base = f"/api/cards/{card}/images"
    first = s.client.post(base + "?placement=question", content=s.png, headers=s.auth)
    assert first.status_code == 200, first.text
    second = s.client.post(base + "?placement=answer", content=s.png, headers=s.auth)
    assert second.status_code == 200, second.text
    images = second.json()["images"]
    assert len(images) == 2
    assert [i["placement"] for i in images] == ["question", "answer"]
    one, two = [i["url"] for i in images]
    assert s.client.get(one, headers=s.other_auth).status_code == 404
    assert s.client.delete(one, headers=s.other_auth).status_code == 404
    assert s.client.patch(two, headers=s.auth, json={"placement": "question", "alt": "Second"}).status_code == 200
    remaining = s.client.delete(one, headers=s.auth)
    assert len(remaining.json()["images"]) == 1
    assert s.client.get(two, headers=s.auth).status_code == 200
    assert db.delete_card(s.uid, card)
    assert not s.objects

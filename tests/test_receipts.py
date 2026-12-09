import base64
import io
import json
import re
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
from PIL import Image
from sqlalchemy import func, select

from app import config, receipts
from app.db import SessionLocal
from app.models import Category, Expense
from app.rules import ordered_rules

GOOD = {"readable": True, "merchant": "Kopi Kenangan Senayan City", "date": "2026-12-08", "time": "14:35",
        "total": 125000, "items": "2 iced coffees, 1 croissant", "payment": "QRIS",
        "category": "Dining & Food Delivery", "confidence": "high", "reason": "Coffee shop receipt"}


class FakeClient:
    def __init__(self, answer=GOOD, stop="end_turn", raise_exc=None):
        self.answer, self.stop, self.raise_exc, self.calls = answer, stop, raise_exc, []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        if self.raise_exc:
            raise self.raise_exc
        return NS(stop_reason=self.stop, content=[NS(type="text", text=json.dumps(self.answer))])


@pytest.fixture()
def ai(monkeypatch, client):
    monkeypatch.setattr(config, "AI_SUGGESTIONS", True)
    fake = FakeClient()
    monkeypatch.setattr(receipts, "make_client", lambda: fake)
    return fake


def photo(w=3000, h=4000, fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format=fmt)
    return buf.getvalue()


def scan(authed, data=None, name="receipt.png", mime="image/png"):
    return authed.post("/receipts/scan", files={"file": (name, data if data is not None else photo(), mime)})


def cid(name):
    with SessionLocal() as s:
        return s.scalar(select(Category.id).where(Category.name == name))


def token_from(html):
    m = re.search(r'name="receipt_token" value="([0-9a-f]{24})"', html)
    return m.group(1) if m else None


def test_scan_prefills_form_and_sends_small_image(ai, authed):
    r = scan(authed)
    html = r.text
    assert 'value="125.000"' in html and 'value="Kopi Kenangan Senayan City"' in html
    assert 'value="2026-12-08T14:35"' in html and "2 iced coffees, 1 croissant · QRIS" in html
    assert f'<option value="{cid("Dining & Food Delivery")}" selected>' in html
    assert "Coffee shop receipt" in html and token_from(html)
    req = ai.calls[0]
    assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default"
    schema = req["output_config"]["format"]["schema"]
    assert "Dining & Food Delivery" in schema["properties"]["category"]["enum"] and schema["additionalProperties"] is False
    img_block = req["messages"][0]["content"][0]
    assert img_block["type"] == "image" and img_block["source"]["media_type"] == "image/jpeg"
    sent = Image.open(io.BytesIO(base64.b64decode(img_block["source"]["data"])))
    assert max(sent.size) <= 1600                                   # 3000x4000 photo was downscaled


def test_save_attaches_receipt_and_delete_removes_it(ai, authed):
    token = token_from(scan(authed).text)
    authed.post("/expenses/save", data={"occurred_at": "2026-12-08T14:35", "amount": "125.000",
                                        "merchant": "Kopi Kenangan Senayan City", "category_id": cid("Dining & Food Delivery"),
                                        "receipt_token": token})
    with SessionLocal() as s:
        e = s.scalar(select(Expense).where(Expense.merchant == "Kopi Kenangan Senayan City"))
    assert receipts.receipt_path(e.id).exists() and not receipts.temp_path(token).exists()
    r = authed.get(f"/receipts/{e.id}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert "View receipt" in authed.get(f"/expenses/{e.id}").text
    authed.post(f"/expenses/{e.id}/delete")
    assert not receipts.receipt_path(e.id).exists()
    assert authed.get(f"/receipts/{e.id}").status_code == 404


def test_matching_expense_offered_and_attach_categorises_it(ai, authed):
    with SessionLocal() as s:
        s.add(Expense(occurred_at=datetime(2026, 12, 8, 0, 0), amount=125000, merchant="KOPI KENAN",
                      source="statement", external_ref="stmt:x"))
        s.commit()
    html = scan(authed).text
    assert "Already recorded?" in html and "KOPI KENAN" in html and "Use receipt for this" in html
    with SessionLocal() as s:
        existing = s.scalar(select(Expense).where(Expense.merchant == "KOPI KENAN"))
    r = authed.post("/receipts/attach", data={"expense_id": existing.id, "receipt_token": token_from(html),
                                              "category_id": cid("Dining & Food Delivery"),
                                              "items": "2 iced coffees", "remember": "1"})
    assert "Receipt attached to" in r.text and "categorised as Dining" in r.text
    with SessionLocal() as s:
        e = s.get(Expense, existing.id)
        assert e.category_id == cid("Dining & Food Delivery") and e.category_locked and e.description == "2 iced coffees"
        assert s.scalar(select(func.count()).select_from(Expense)) == 1          # no duplicate created
        assert ordered_rules(s)[0].pattern == "KOPI KENAN"                       # future statement rows follow
    assert receipts.receipt_path(existing.id).exists()


def test_unreadable_refusal_and_api_error(ai, authed, monkeypatch):
    ai.answer = {**GOOD, "readable": False, "total": 0}
    r = scan(authed)
    assert "couldn" in r.text.lower() and "sharper" in r.text and token_from(r.text)   # photo kept for manual entry
    ai.answer, ai.stop = GOOD, "refusal"
    assert "declined" in scan(authed).text
    ai.stop, ai.raise_exc = "end_turn", ConnectionError("down")
    assert "Couldn&#39;t reach Claude" in scan(authed).text or "Couldn't reach Claude" in scan(authed).text


def test_file_types(ai, authed):
    assert "doesn" in scan(authed, b"hello", "x.txt", "text/plain").text
    heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
    assert "HEIC photos" in scan(authed, heic, "IMG.HEIC", "image/heic").text
    r = scan(authed, b"%PDF-1.4 fake receipt", "r.pdf", "application/pdf")
    assert ai.calls[-1]["messages"][0]["content"][0]["type"] == "document" and 'value="125.000"' in r.text
    assert not token_from(r.text)                               # PDFs aren't kept as images


def test_disabled(authed, monkeypatch):
    monkeypatch.setattr(config, "AI_SUGGESTIONS", False)
    r = scan(authed)
    assert "needs an Anthropic API key" in r.text
    assert "Scan a receipt" not in authed.get("/expenses/new").text


def test_when_and_token_guard():
    assert receipts.when({"date": "2026-12-08", "time": "9:05"}) == datetime(2026, 12, 8, 9, 5)
    assert receipts.when({"date": "2099-01-01", "time": ""}).year != 2099        # future -> now
    assert receipts.when({"date": "08/12/26", "time": ""}).date() == datetime.now().date()
    with pytest.raises(receipts.ReceiptError):
        receipts.temp_path("../../etc/passwd")

from datetime import datetime
from types import SimpleNamespace as NS

import pytest
from sqlalchemy import select

from app import ai_suggest, config
from app.db import SessionLocal
from app.models import Category, Expense, MerchantSuggestion


def block(**kw):
    return NS(**kw)


def tool_answer(category, confidence="high", reason="Indonesian coffee chain"):
    return NS(stop_reason="tool_use", content=[
        block(type="tool_use", name="suggest_category", input={"category": category, "confidence": confidence, "reason": reason})])


class FakeClient:
    """Stands in for anthropic.Anthropic(): records requests, replays scripted responses."""
    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        nxt = self.script.pop(0)
        return nxt(kw) if callable(nxt) else nxt


def add(merchant, kind=None, description="", cat=None):
    with SessionLocal() as s:
        s.add(Expense(occurred_at=datetime(2026, 11, 28, 9), amount=123_456, merchant=merchant,
                      email_kind=kind, description=description, source="email" if kind else "manual",
                      category_id=cat))
        s.commit()


@pytest.fixture()
def ai_on(monkeypatch, client):
    monkeypatch.setattr(config, "AI_SUGGESTIONS", True)
    monkeypatch.setattr(config, "AI_DAILY_LIMIT", 30)
    return client


def suggestions():
    with SessionLocal() as s:
        return {x.merchant: x for x in s.scalars(select(MerchantSuggestion))}


def test_candidates_skip_transfers_ruled_and_known(ai_on):
    add("Kopi Kenangan"); add("Kopi Kenangan")
    add("HOUSEHOLD HELPER", kind="transfer")          # a person: never sent
    add("INDOMARET KEMANG")                           # starter rule covers it
    add("VaultAutoMuseum", kind="qris", description="JAKARTA SELAT, 12410, ID")
    with SessionLocal() as s:
        s.add(MerchantSuggestion(merchant_key="ALREADY DONE", merchant="Already Done", status="dismissed"))
        s.commit()
    add("Already Done")
    with SessionLocal() as s:
        got = ai_suggest.candidates(s, 10)
    assert got == [("Kopi Kenangan", ""), ("VaultAutoMuseum", "JAKARTA SELAT, 12410, ID")]


def test_run_sends_only_name_and_location_and_records_suggestion(ai_on):
    add("VaultAutoMuseum", kind="qris", description="JAKARTA SELAT, 12410, ID")
    fake = FakeClient([tool_answer("Entertainment", "medium", "Car museum in South Jakarta")])
    assert ai_suggest.run(client=fake) == {"suggested": 1, "unknown": 0, "failed": 0}
    req = fake.calls[0]
    assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default"
    assert req["betas"] == ["server-side-fallback-2026-07-01"]
    tools = {t["name"]: t for t in req["tools"]}
    assert tools["web_search"]["type"] == "web_search_20260209"
    assert tools["suggest_category"]["strict"] is True
    assert "Entertainment" in tools["suggest_category"]["input_schema"]["properties"]["category"]["enum"]
    sent = req["messages"][0]["content"]
    assert "VaultAutoMuseum" in sent and "JAKARTA SELAT" in sent and "123" not in sent.split("Merchant name")[1]
    s = suggestions()["VaultAutoMuseum"]
    assert s.status == "pending" and s.category.name == "Entertainment" and s.confidence == "medium"


def test_pause_turn_is_resumed_and_web_use_noted(ai_on):
    add("PT ABADI JAYA SENTOSA")
    paused = NS(stop_reason="pause_turn", content=[block(type="server_tool_use", name="web_search")])
    fake = FakeClient([paused, tool_answer("Shopping", reason="Furniture store")])
    ai_suggest.run(client=fake)
    assert len(fake.calls) == 2
    assert fake.calls[1]["messages"][1] == {"role": "assistant", "content": paused.content}
    s = suggestions()["PT ABADI JAYA SENTOSA"]
    assert s.used_web and s.category.name == "Shopping"


def test_unknown_refusal_and_daily_cap(ai_on, monkeypatch):
    add("ZZQX"); add("Mystery Shop")
    refusal = NS(stop_reason="refusal", content=[])
    fake = FakeClient([tool_answer("UNKNOWN", "low", "Couldn't identify"), refusal])
    counts = ai_suggest.run(client=fake)
    assert counts == {"suggested": 0, "unknown": 1, "failed": 1}
    st = {k: v.status for k, v in suggestions().items()}
    assert sorted(st.values()) == ["failed", "unknown"]

    add("Another Place")
    monkeypatch.setattr(config, "AI_DAILY_LIMIT", 2)   # two look-ups already today
    fake2 = FakeClient([])
    assert ai_suggest.run(client=fake2) == {"suggested": 0, "unknown": 0, "failed": 0}
    assert fake2.calls == [] and "Daily limit" in ai_suggest.status["last_error"]


def test_disabled_without_key(client, monkeypatch):
    monkeypatch.setattr(config, "AI_SUGGESTIONS", False)
    assert ai_suggest.run(client=FakeClient([])) == {}
    assert not ai_suggest.run_in_background()


def test_rules_page_accept_and_dismiss(ai_on, authed):
    add("Kopi Kenangan"); add("Kopi Kenangan"); add("Toko Misteri")  # most-used merchant is looked up first
    ai_suggest.run(client=FakeClient([tool_answer("Dining & Food Delivery"), tool_answer("Shopping", "low", "Small shop")]))
    page = authed.get("/settings/rules").text
    assert "Suggest categories" in page and "Indonesian coffee chain" in page and "(low confidence)" in page
    with SessionLocal() as s:
        dining = s.scalar(select(Category.id).where(Category.name == "Dining & Food Delivery"))
    assert f'<option value="{dining}" selected>' in page and ">Accept<" in page

    sid = suggestions()["Toko Misteri"].id
    authed.post(f"/settings/suggestions/{sid}/dismiss")
    assert suggestions()["Toko Misteri"].status == "dismissed"
    assert "Small shop" not in authed.get("/settings/rules").text

    authed.post("/settings/rules/add", data={"pattern": "Kopi Kenangan", "match_type": "contains",
                                             "category_id": dining, "apply_now": "1"})
    with SessionLocal() as s:
        assert s.scalar(select(Expense).where(Expense.merchant == "Kopi Kenangan")).category_id == dining


def test_rules_page_hint_when_off(authed, monkeypatch):
    monkeypatch.setattr(config, "AI_SUGGESTIONS", False)
    add("Somewhere")
    page = authed.get("/settings/rules").text
    assert "add an Anthropic API key" in page and "Suggest categories" not in page

"""Запросы к Claude API через настоящий SDK anthropic, но на поддельный сервер."""

import json

import anthropic
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from claude_ai import Claude, ClaudeAuthError, ClaudeError
from site_check import SiteCheck
from sources import Company
from tests.fakes import observations


class FakeAnthropic:
    def __init__(self):
        self.requests: list[tuple[dict, dict]] = []
        self.reply: dict = {}
        self.status = 200

    async def messages(self, request: web.Request) -> web.Response:
        self.requests.append((json.loads(await request.read()), dict(request.headers)))
        if self.status != 200:
            return web.json_response(
                {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}},
                status=self.status,
            )
        return web.json_response(self.reply)

    def text_reply(self, text: str, stop_reason: str = "end_turn") -> None:
        self.reply = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": text}]
            if text
            else [],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 50},
        }


@pytest.fixture
async def fake():
    fake = FakeAnthropic()
    app = web.Application()
    app.router.add_post("/v1/messages", fake.messages)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url(""))
    yield fake
    await server.close()


def make_claude(fake, model="claude-opus-5-5") -> Claude:
    client = anthropic.AsyncAnthropic(api_key="test-key", base_url=fake.url, max_retries=0)
    return Claude(client, model)


def sample() -> tuple[Company, SiteCheck]:
    company = Company(name="Стоматология «Пример»", website="http://example-dent.ru", category="Стоматология", city="Казань", source="2gis")
    check = SiteCheck(url="http://example-dent.ru", final_url="https://example-dent.ru/", ok=True, https=True, text="Лечение зубов. Запись по телефону.")
    return company, check


async def test_analyze_site_request_and_parsing(fake):
    fake.text_reply(observations().model_dump_json())
    company, check = sample()
    result = await make_claude(fake).analyze_site(company, check)

    assert result.industry == "стоматология"
    assert result.booking_method == "phone_only"

    body, headers = fake.requests[0]
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 16000
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "booking_method" in body["output_config"]["format"]["schema"]["properties"]
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    assert "thinking" not in body  # Opus 5.5 думает сам (adaptive), отключать нельзя
    prompt = body["messages"][0]["content"]
    assert "<site_text>\nЛечение зубов. Запись по телефону.\n</site_text>" in prompt
    assert "Итог технической проверки сайта" in prompt and "Казань" in prompt


async def test_refusal_and_broken_json(fake):
    company, check = sample()
    claude = make_claude(fake)
    fake.text_reply("", stop_reason="refusal")
    with pytest.raises(ClaudeError, match="отказался"):
        await claude.analyze_site(company, check)
    fake.text_reply('{"industry": "нет остальных полей"}')
    with pytest.raises(ClaudeError, match="не по схеме"):
        await claude.analyze_site(company, check)


async def test_bad_key(fake):
    fake.status = 401
    company, check = sample()
    with pytest.raises(ClaudeAuthError, match="ANTHROPIC_API_KEY"):
        await make_claude(fake).analyze_site(company, check)


async def test_drafts_and_proposal(fake):
    lead = {
        "name": "Стоматология «Пример»",
        "url": "https://example-dent.ru/",
        "city": "Казань",
        "site_score": 38,
        "mobile_score": 25,
        "problems": ["нет meta viewport"],
        "offers": ["Улучшение мобильной версии"],
        "observations": observations().model_dump(),
    }
    claude = make_claude(fake)
    drafts = {"drafts": [{"approach": f"Подход {i}", "text": f"Текст {i}"} for i in range(1, 5)]}
    fake.text_reply(json.dumps(drafts, ensure_ascii=False))
    result = await claude.outreach_drafts(lead, "Меня зовут Иван, telegram @ivan")
    assert [d.text for d in result] == ["Текст 1", "Текст 2", "Текст 3"]  # лишние варианты отброшены
    body, _ = fake.requests[-1]
    assert body["output_config"]["effort"] == "medium"
    assert "Меня зовут Иван" in body["messages"][0]["content"]
    assert "нет meta viewport" in body["messages"][0]["content"]

    fake.text_reply("КП для стоматологии\n1. Мобильная версия — [стоимость]")
    text = await claude.proposal(lead, "")
    assert text.startswith("КП для стоматологии")
    body, _ = fake.requests[-1]
    assert "output_config" in body and "format" not in body["output_config"]


async def test_models_without_fallbacks(fake):
    fake.text_reply(observations().model_dump_json())
    company, check = sample()
    await make_claude(fake, model="claude-haiku-5-5").analyze_site(company, check)
    body, headers = fake.requests[0]
    assert "fallbacks" not in body
    assert "server-side-fallback" not in headers.get("anthropic-beta", "")

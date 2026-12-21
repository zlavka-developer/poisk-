"""Сквозной тест: бот общается с поддельным Telegram и проверяет локальные сайты.

Вместо Claude — заглушка, а в тестах с пометкой @without_claude — настоящие правила и шаблоны.
"""

import asyncio
import contextlib
import functools
import json
from dataclasses import replace

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.methods import GetMe
from aiogram.types import Update
from aiohttp import web
from aiohttp.test_utils import TestServer

import bot as bot_module
from pipeline import LeadFinder
from rules import Rules
from settings import Settings, load_scoring
from site_check import SiteFetcher, make_session
from sources import Company
from storage import Storage
from tests.fakes import FakeClaude, SocialSite, bad_site_app, good_site_app, social_reader

TOKEN = "123456:TEST-token"
OWNER, STRANGER = 100, 200


class FakeTelegram:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.updates: list[dict] = []  # что «написали» боту: отдаём один раз по getUpdates
        self.next_id = 1000

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post(r"/bot{token}/{method}", self.handle)
        return app

    async def handle(self, request: web.Request) -> web.Response:
        method = request.match_info["method"]
        fields = dict(await request.post())
        if "reply_markup" in fields:
            fields["reply_markup"] = json.loads(fields["reply_markup"])
        self.calls.append((method, fields))
        if method in ("sendMessage", "editMessageText"):
            self.next_id += 1
            return web.json_response(
                {
                    "ok": True,
                    "result": {
                        "message_id": self.next_id,
                        "date": 1700000000,
                        "chat": {"id": int(fields.get("chat_id", OWNER)), "type": "private"},
                        "text": fields.get("text", ""),
                    },
                }
            )
        if method == "getMe":
            # Настоящий Telegram присылает и все флажки бота, без них aiogram ответ не примет
            flags = {name: False for name, info in GetMe.__returning__.model_fields.items() if info.is_required()}
            me = flags | {"id": 123456, "is_bot": True, "first_name": "Lead Finder", "username": "test_bot"}
            return web.json_response({"ok": True, "result": me})
        if method == "getUpdates":
            updates, self.updates = self.updates, []
            if not updates:
                await asyncio.sleep(0.05)
            return web.json_response({"ok": True, "result": updates})
        return web.json_response({"ok": True, "result": True})

    def sent(self, chat_id: int = OWNER) -> list[dict]:
        return [f for m, f in self.calls if m == "sendMessage" and int(f["chat_id"]) == chat_id]

    def texts(self, chat_id: int = OWNER) -> list[str]:
        return [f["text"] for f in self.sent(chat_id)]

    def clear(self) -> None:
        self.calls.clear()


def text_update(number: int, text: str, user: int = OWNER) -> dict:
    return {
        "update_id": number,
        "message": {
            "message_id": number,
            "date": 1700000000,
            "chat": {"id": user, "type": "private"},
            "from": {"id": user, "is_bot": False, "first_name": "Тест"},
            "text": text,
        },
    }


class FakeSource:
    name = "fake"

    def __init__(self, sites: list[str]):
        self.sites = sites

    async def search(self, city, category):
        if category == "Маникюр":  # мастера: вместо сайта — Instagram, VK, Telegram
            yield Company("Ногти у Анны", "https://www.instagram.com/nails_kazan/", category, city, "fake",
                          phones=["89991234567"])
            yield Company("Брови Марии", "", category, city, "fake", links={"telegram": "https://t.me/brovi_kzn"})
            yield Company("Студия «Лак»", "", category, city, "fake", links={"vk": "https://vk.com/lak_studio"})
            yield Company("Закрытый профиль", "", category, city, "fake", links={"instagram": "closed_master"})
            return
        bad, good = self.sites
        yield Company("Стоматология «Пример»", bad, category, city, "fake", phones=["+7 (843) 123-45-67"], address="Пушкина, 1")
        yield Company("Филиал того же сайта", bad + "filial", category, city, "fake")
        yield Company("Без сайта", "", category, city, "fake")
        yield Company("Только ВКонтакте", "https://vk.com/clinic", category, city, "fake")
        yield Company("Клиника «Улыбка»", good, category, city, "fake")


@pytest.fixture
def analyst():
    return FakeClaude()


without_claude = pytest.mark.parametrize("analyst", [Rules()], ids=["rules"])


@pytest.fixture
async def world(analyst):
    telegram = FakeTelegram()
    social = SocialSite()
    servers = [TestServer(telegram.app()), TestServer(bad_site_app()), TestServer(good_site_app()), TestServer(social.app())]
    for server in servers:
        await server.start_server()
    tg_server, bad_server, good_server, social_server = servers

    site_session = make_session(allow_private=True)
    storage = Storage(":memory:")
    sites = [str(bad_server.make_url("/")), str(good_server.make_url("/"))]
    fetcher = SiteFetcher(site_session, allow_private=True)
    finder = LeadFinder(
        storage=storage,
        fetcher=fetcher,
        analyst=analyst,
        scoring=load_scoring(),
        sources={"fake": FakeSource(sites)},
        social=social_reader(fetcher, social_server),
    )
    app = bot_module.App(
        storage=storage,
        finder=finder,
        analyst=analyst,
        # Соцсети включаются в тестах мастеров, остальные тесты — про сайты
        base_settings=Settings(
            city="", categories=["Стоматология"], sources=["fake"], about_me="Я Иван, делаю сайты", check_socials=False
        ),
        scoring=load_scoring(),
    )
    session = AiohttpSession(api=TelegramAPIServer.from_base(str(tg_server.make_url(""))))
    bot = Bot(TOKEN, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = bot_module.build_dispatcher(app)

    class World:
        pass

    w = World()
    w.telegram, w.app, w.bot, w.dp, w.claude, w.sites = telegram, app, bot, dp, analyst, sites
    w.update_id = 0

    async def say(text: str, user: int = OWNER) -> None:
        w.update_id += 1
        update = Update.model_validate(text_update(w.update_id, text, user), context={"bot": bot})
        await dp.feed_update(bot, update)

    async def press(data: str, user: int = OWNER, message_id: int = 555) -> None:
        w.update_id += 1
        update = Update.model_validate(
            {
                "update_id": w.update_id,
                "callback_query": {
                    "id": f"cb{w.update_id}",
                    "from": {"id": user, "is_bot": False, "first_name": "Тест"},
                    "chat_instance": "ci",
                    "data": data,
                    "message": {
                        "message_id": message_id,
                        "date": 1700000000,
                        "chat": {"id": user, "type": "private"},
                        "text": "карточка",
                    },
                },
            },
            context={"bot": bot},
        )
        await dp.feed_update(bot, update)

    w.say, w.press = say, press
    yield w

    await bot.session.close()
    await site_session.close()
    storage.close()
    for server in servers:
        await server.close()


def buttons(markup: dict) -> list[str]:
    return [b["text"] for row in markup["inline_keyboard"] for b in row]


async def test_owner_and_strangers(world):
    await world.say("/start", OWNER)
    assert "Lead Finder" in world.telegram.texts()[-1]
    assert "/city Казань" in world.telegram.texts()[-1]
    assert world.app.owners() == {OWNER}

    await world.say("/start", STRANGER)
    await world.say("/search", STRANGER)
    assert all("только владелец" in t for t in world.telegram.texts(STRANGER))
    assert world.app.owners() == {OWNER}

    await world.press("lead:why:1", STRANGER)
    answers = [f for m, f in world.telegram.calls if m == "answerCallbackQuery"]
    assert answers[-1]["text"] == "Нет доступа"


async def test_search_and_buttons(world):
    await world.say("/start")
    await world.say("/search")
    assert "Сначала укажи город" in world.telegram.texts()[-1]

    await world.say("/city Казань")
    assert "Казань" in world.telegram.texts()[-1]
    world.telegram.clear()

    await world.say("/search")
    await world.app.search_task
    texts = world.telegram.texts()

    # Горячий клиент пришёл карточкой, хороший сайт — нет (порог 75)
    cards = [f for f in world.telegram.sent() if "Найден потенциальный клиент" in f["text"]]
    assert len(cards) == 1
    card = cards[0]
    assert "Стоматология «Пример»" in card["text"]
    assert "Выявленные проблемы" in card["text"] and "нет meta viewport" in card["text"]
    assert "HOT" in card["text"] and "+7 (843) 123-45-67" in card["text"] and "Казань, Пушкина, 1" in card["text"]
    assert "1. Улучшение мобильной версии" in card["text"]
    assert buttons(card["reply_markup"]) == ["✉️ Отклик", "📄 Предложение", "🛠 В работу", "📊 Разбор балла", "🙈 Не подходит"]

    summary = texts[-1]
    assert "Поиск закончен" in summary
    assert "Проверено сайтов: 2" in summary
    assert "Горячих: 1" in summary
    assert "без своего сайта — 2" in summary and "уже проверенных — 1" in summary
    assert len(world.claude.analyzed) == 2

    lead = world.app.storage.get_lead_by_domain(world.sites[0].split("//")[1].rstrip("/"))
    assert lead is not None and lead.tier == "hot"
    callback = json.loads(json.dumps(card["reply_markup"]))["inline_keyboard"][0][0]["callback_data"]
    assert callback == f"lead:reply:{lead.id}"

    # Отклик: 3 черновика, бот их не отправляет компании, а показывает владельцу
    world.telegram.clear()
    await world.press(f"lead:reply:{lead.id}")
    texts = world.telegram.texts()
    assert texts[0].startswith("⏳ Claude пишет")
    assert any(m == "deleteMessage" for m, _ in world.telegram.calls)  # «пишет…» убрали
    assert "Черновики отклика" in texts[1] and "Бот ничего не отправляет" in texts[1]
    drafts = [t for t in texts if t.startswith("<b>Вариант")]
    assert len(drafts) == 3
    assert "&lt;b&gt;" in drafts[0]  # текст Claude экранирован
    assert buttons(world.telegram.sent()[-1]["reply_markup"]) == ["🔄 Другие варианты", "📄 Предложение"]
    assert world.claude.drafts_calls == 1 and world.claude.about_me == ["Я Иван, делаю сайты"]

    await world.press(f"lead:reply:{lead.id}")  # второй раз — из базы, без нового запроса
    assert world.claude.drafts_calls == 1
    await world.press(f"lead:reply_new:{lead.id}")
    assert world.claude.drafts_calls == 2

    # В работу: карточка обновилась
    world.telegram.clear()
    await world.press(f"lead:work:{lead.id}")
    edits = [f for m, f in world.telegram.calls if m == "editMessageText"]
    assert "В работе" in edits[-1]["text"]
    assert "✅ В работе" in buttons(edits[-1]["reply_markup"])
    assert world.app.storage.get_lead(lead.id).status == "in_work"

    # Разбор балла
    await world.press(f"lead:why:{lead.id}")
    assert "Разбор балла" in world.telegram.texts()[-1]
    assert "Сайту нужна доработка" in world.telegram.texts()[-1]

    # Коммерческое предложение
    world.telegram.clear()
    await world.press(f"lead:offer:{lead.id}")
    texts = world.telegram.texts()
    assert "Коммерческое предложение" in texts[1]
    assert "[стоимость]" in texts[-1]
    assert buttons(world.telegram.sent()[-1]["reply_markup"]) == ["🔄 Переписать"]
    assert world.claude.proposal_calls == 1

    # Не подходит → Вернуть
    await world.press(f"lead:reject:{lead.id}")
    assert world.app.storage.get_lead(lead.id).status == "rejected"
    edits = [f for m, f in world.telegram.calls if m == "editMessageText"]
    assert buttons(edits[-1]["reply_markup"]) == ["↩️ Вернуть", "📊 Разбор балла"]
    await world.press(f"lead:restore:{lead.id}")
    assert world.app.storage.get_lead(lead.id).status == "new"

    # Список и повторное открытие карточки
    await world.say("/leads")
    assert f"/lead_{lead.id}" in world.telegram.texts()[-1]
    await world.say(f"/lead_{lead.id}")
    assert "Стоматология «Пример»" in world.telegram.texts()[-1]

    # Повторный поиск: все сайты уже проверены, Claude не вызывается
    await world.say("/search")
    await world.app.search_task
    assert len(world.claude.analyzed) == 2
    assert "Новых компаний не нашлось" in world.telegram.texts()[-1]


async def test_check_one_site(world):
    await world.say("/start")
    world.telegram.clear()
    await world.say(f"/check {world.sites[1]}")
    texts = world.telegram.texts()
    assert "Проверяю" in texts[0]
    assert "Сайт проверен" in texts[-1] and "Клиника «Улыбка»" in texts[-1]
    # Тестовый сайт открыт по http — за это минус 10 баллов, остальное в порядке
    assert "Оценка сайта: <b>90/100</b>" in texts[-1] and "Мобильная версия: <b>100/100</b>" in texts[-1]
    assert "сайт работает без HTTPS" in texts[-1] and "1. Перевод на HTTPS" in texts[-1]
    assert "📞 +7 (843) 123-45-67" in texts[-1]  # номер из ссылки tel: красиво оформлен

    await world.say("/check https://2gis.ru/kazan/firm/123")
    assert "не сайт компании" in world.telegram.texts()[-1]

    await world.say("/check http://127.0.0.1:9/")
    assert "Сайт не удалось проверить" in world.telegram.texts()[-1]

    await world.say("привет")
    assert "Пришли ссылку на сайт" in world.telegram.texts()[-1]


async def test_settings_commands(world):
    await world.say("/start")
    await world.say("/categories + Пекарня, стоматология")
    assert world.app.settings().categories == ["Стоматология", "Пекарня"]
    await world.say("/categories - Стоматология")
    assert world.app.settings().categories == ["Пекарня"]
    await world.say("/categories -Пекарня")
    assert "хотя бы одна" in world.telegram.texts()[-1]
    await world.say("/categories reset")
    assert world.app.settings().categories == ["Стоматология"]

    await world.say("/city Нижний   Новгород")
    await world.say("/settings")
    text = world.telegram.texts()[-1]
    assert "Нижний Новгород" in text and "Стоматология" in text and "fake-claude" in text


async def test_scheduler_runs_search(world, monkeypatch):
    await world.say("/start")
    await world.say("/city Казань")
    world.app.base_settings.search_interval_hours = 24

    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)
        if len(sleeps) > 2:
            raise RuntimeError("stop")

    monkeypatch.setattr(bot_module.asyncio, "sleep", fake_sleep)
    with pytest.raises(RuntimeError):
        await bot_module.scheduler(world.app, world.bot, first_delay=0)
    monkeypatch.undo()
    assert world.app.search_task is not None
    await world.app.search_task
    assert len(world.claude.analyzed) == 2
    assert world.app.storage.get_setting("last_run")


class SlowSource:
    name = "fake"

    async def search(self, city, category):
        await asyncio.sleep(60)  # справочник «думает» — успеем нажать /stop
        yield Company("Не дождались", "https://late.ru/", category, city, "fake")


async def test_stop_search(world):
    await world.say("/start")
    await world.say("/city Казань")
    await world.say("/stop")
    assert world.telegram.texts()[-1] == "Поиск сейчас не идёт."

    world.app.finder.sources["fake"] = SlowSource()
    await world.say("/search")
    await asyncio.sleep(0.05)
    assert world.app.searching
    await world.say("/search")
    assert "Поиск уже идёт" in world.telegram.texts()[-1]

    await world.say("/stop")
    with contextlib.suppress(asyncio.CancelledError):
        await world.app.search_task
    texts = world.telegram.texts()
    assert "Останавливаю поиск…" in texts
    assert texts[-1].startswith("⏹ Поиск остановлен")
    assert not world.app.searching
    assert world.app.storage.get_setting("last_run")
    assert world.claude.analyzed == []


MASTER_BUTTONS = ["✉️ Отклик", "📄 Предложение", "🛠 В работу", "📊 Разбор балла", "🙈 Не подходит"]


async def test_masters_without_site(world):
    world.app.base_settings = replace(world.app.base_settings, categories=["Маникюр"], check_socials=True)
    await world.say("/start")
    await world.say("/city Казань")
    world.telegram.clear()
    await world.say("/search")
    await world.app.search_task

    cards = [f for f in world.telegram.sent() if "Найден потенциальный клиент" in f["text"]]
    assert len(cards) == 3  # Instagram, Telegram и VK; закрытый Instagram — только в /leads
    nails = next(card for card in cards if "Ногти у Анны" in card["text"])
    text = nails["text"]
    assert "без сайта, запись через директ" in text
    assert "<b>Ногти у Анны</b> · Маникюр" in text
    assert 'instagram.com/nails_kazan</a> · 2,4 тыс. подписчиков' in text
    assert "📞 +7 (999) 123-45-67" in text and "📍 Казань" in text
    assert "В шапке профиля" in text and "Запись в директ 💅" in text
    assert "• запись через директ — клиенты ждут ответа и уходят" in text
    assert "Запись: через директ" in text and "1. Telegram-бот для записи" in text and "HOT" in text
    assert buttons(nails["reply_markup"]) == MASTER_BUTTONS

    studio = next(card for card in cards if "Студия «Лак»" in card["text"])["text"]
    assert "📱 VK" in studio and "запись в личку" in studio
    assert "📞 +7 (999) 000-11-22" in studio  # номер из описания группы
    assert any("📱 Telegram" in card["text"] and "Брови Марии" in card["text"] for card in cards)
    assert world.claude.analyzed == []  # Claude для профилей не нужен

    summary = world.telegram.texts()[-1]
    assert "Профилей без сайта (Instagram, VK, Telegram): 4, шапку прочитал у 3" in summary
    assert "Instagram не показал профили без входа" in summary
    assert "без сайта и соцсетей — 0" in summary

    lead = world.app.storage.get_lead_by_domain("instagram.com/nails_kazan")
    assert lead.kind == "social" and lead.tier == "hot"

    # Разбор балла: без «оценки сайта»
    await world.press(f"lead:why:{lead.id}")
    why = world.telegram.texts()[-1]
    assert "Своего сайта нет" in why and "Оценка сайта" not in why

    # Отклик: Claude получает шапку профиля и то, как мастер записывает клиентов
    await world.press(f"lead:reply:{lead.id}")
    context = world.claude.contexts[-1]
    assert context["kind"] == "social" and context["booking"]["method"] == "direct"
    assert "Запись в директ" in context["profile"]["bio"]
    assert len([t for t in world.telegram.texts() if t.startswith("<b>Вариант")]) == 3

    # Закрытый профиль: тёплый, открыть его можно по ссылке
    closed = world.app.storage.get_lead_by_domain("instagram.com/closed_master")
    assert closed.tier == "warm"
    await world.say(f"/lead_{closed.id}")
    text = world.telegram.texts()[-1]
    assert "Шапку профиля прочитать не удалось" in text and "Открой профиль по ссылке сам" in text
    assert 'href="https://www.instagram.com/closed_master/"' in text

    await world.say("/leads")
    assert "instagram.com/nails_kazan" in world.telegram.texts()[-1]


async def test_check_profile_by_link(world):
    await world.say("/start")
    world.telegram.clear()
    await world.say("/check https://www.instagram.com/online_brows/")
    texts = world.telegram.texts()
    assert texts[0] == "🔎 Смотрю профиль Instagram @online_brows…"
    assert "Брови и ресницы" in texts[-1] and "Запись: онлайн-запись по ссылке" in texts[-1]
    assert "📞 +7 (999) 000-11-22" in texts[-1]

    # Ссылку можно просто прислать сообщением
    await world.say("Вот мастер: https://t.me/brovi_kzn посмотри")
    assert "Брови Казань — Мария" in world.telegram.texts()[-1]
    assert "запись в личку" in world.telegram.texts()[-1]

    await world.say("/check https://vk.com/clinic")
    assert "Клиника «Улыбка»" in world.telegram.texts()[-1] and "📱 VK" in world.telegram.texts()[-1]

    await world.say("/check https://www.instagram.com/p/C1x2y3z/")
    assert "ссылкой на сам профиль" in world.telegram.texts()[-1]


async def test_categories_take_turns(world):
    categories = ["Стоматология", "Маникюр", "Кафе"]
    world.app.base_settings = replace(world.app.base_settings, categories=categories, max_sites_per_run=1)
    await world.say("/start")
    await world.say("/city Казань")
    await world.say("/search")
    await world.app.search_task
    assert world.app.storage.get_setting("category_cursor") == 1  # дошли только до стоматологии

    world.telegram.clear()
    await world.say("/search")
    await world.app.search_task
    edits = [f["text"] for m, f in world.telegram.calls if m == "editMessageText"]
    assert edits[0] == "🔎 Маникюр: ищу компании в справочниках…"  # продолжили со следующей
    assert world.app.storage.get_setting("category_cursor") == 0
    assert "max_sites_per_run" in world.telegram.texts()[-1]


# ---------------------------------------------------------------- без ключа Claude: правила и шаблоны


def draft_texts(world) -> list[str]:
    """Тексты черновиков из сообщений «Вариант 1», «Вариант 2», «Вариант 3»."""
    texts = [t for t in world.telegram.texts() if t.startswith("<b>Вариант")]
    return [t.split("<pre>")[1].removesuffix("</pre>") for t in texts]


@without_claude
async def test_search_and_drafts_without_claude(world):
    await world.say("/start")
    await world.say("/city Казань")
    await world.say("/settings")
    settings_text = world.telegram.texts()[-1]
    assert "без Claude, бесплатно" in settings_text and "Письма подписываю: Иван — /about" in settings_text

    world.telegram.clear()
    await world.say("/search")
    await world.app.search_task
    cards = [f for f in world.telegram.sent() if "Найден потенциальный клиент" in f["text"]]
    assert len(cards) == 1
    card = cards[0]["text"]
    assert "HOT" in card and "<b>Стоматология «Пример»</b>" in card
    assert "• нет meta viewport" in card and "1. Улучшение мобильной версии" in card
    assert "Проверено сайтов: 2" in world.telegram.texts()[-1] and "Ошибки" not in world.telegram.texts()[-1]
    good = world.app.storage.get_lead_by_domain(world.sites[1].split("//")[1].rstrip("/"))
    assert good.tier == "cold" and good.name == "Клиника «Улыбка»"

    # Отклик: шаблон готов сразу, поэтому никаких «⏳ Claude пишет…»
    lead = world.app.storage.get_lead_by_domain(world.sites[0].split("//")[1].rstrip("/"))
    world.telegram.clear()
    await world.press(f"lead:reply:{lead.id}")
    assert "Черновики отклика" in world.telegram.texts()[0] and "проверь, что всё так и есть" in world.telegram.texts()[0]
    first = draft_texts(world)
    assert len(first) == 3 and all("Иван" in text and "[Имя]" not in text for text in first)
    assert "127.0.0.1" in first[0]
    assert buttons(world.telegram.sent()[-1]["reply_markup"]) == ["🔄 Другие варианты", "📄 Предложение"]

    # Второй раз — те же тексты из базы, «Другие варианты» — новые
    world.telegram.clear()
    await world.press(f"lead:reply:{lead.id}")
    assert draft_texts(world) == first
    world.telegram.clear()
    await world.press(f"lead:reply_new:{lead.id}")
    second = draft_texts(world)
    assert all(a != b for a, b in zip(first, second, strict=True))

    # Предложение: шаблон один, поэтому кнопки «Переписать» нет
    world.telegram.clear()
    await world.press(f"lead:offer:{lead.id}")
    texts = world.telegram.texts()
    assert "Коммерческое предложение для «Стоматология «Пример»»" in texts[0] and "[стоимость]" in texts[-1]
    assert "Удобная версия для телефона" in texts[-1]
    assert "reply_markup" not in world.telegram.sent()[-1]
    assert not any("⏳" in text or "Claude" in text for text in texts)

    await world.press(f"lead:why:{lead.id}")
    assert "Разбор балла" in world.telegram.texts()[-1] and "Claude" not in world.telegram.texts()[-1]


@without_claude
async def test_masters_without_claude(world):
    world.app.base_settings = replace(world.app.base_settings, categories=["Маникюр"], check_socials=True)
    await world.say("/start")
    await world.say("/city Казань")
    await world.say("/search")
    await world.app.search_task

    lead = world.app.storage.get_lead_by_domain("instagram.com/nails_kazan")
    assert lead.tier == "hot"
    world.telegram.clear()
    await world.press(f"lead:reply:{lead.id}")
    assert "загляни в профиль" in world.telegram.texts()[0]
    assert "Запись в директ 💅" in draft_texts(world)[0]
    await world.press(f"lead:offer:{lead.id}")
    assert "Telegram-бот для записи" in world.telegram.texts()[-1]

    # Шапку закрытого профиля бот не видел — и не пишет, что видел
    closed = world.app.storage.get_lead_by_domain("instagram.com/closed_master")
    world.telegram.clear()
    for action in ("reply", "reply_new", "reply_new", "offer"):
        await world.press(f"lead:{action}:{closed.id}")
    assert not any("Вижу" in text or "Из профиля" in text for text in world.telegram.texts())


@without_claude
async def test_check_one_site_without_claude(world):
    await world.say("/start")
    await world.say(f"/check {world.sites[1]}")
    card = world.telegram.texts()[-1]
    assert "Сайт проверен" in card and "Клиника «Улыбка»" in card and "Оценка сайта: <b>90/100</b>" in card


async def test_main_needs_only_telegram_token(monkeypatch, no_claude_access):
    """Настоящий запуск: ключа Claude нет, только токен Telegram. Бот стартует и отвечает на /start."""
    monkeypatch.setattr(bot_module, "load_dotenv", lambda: None)  # чтобы не подхватить чужой .env
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="BOT_TOKEN"):
        await bot_module.main()

    telegram = FakeTelegram()
    telegram.updates = [text_update(1, "/start"), text_update(2, "/settings"), text_update(3, "/start", STRANGER)]
    server = TestServer(telegram.app())
    await server.start_server()
    session = AiohttpSession(api=TelegramAPIServer.from_base(str(server.make_url(""))))
    monkeypatch.setattr(bot_module, "Bot", functools.partial(Bot, session=session))
    monkeypatch.setenv("BOT_TOKEN", TOKEN)
    monkeypatch.setenv("DB_PATH", str(no_claude_access / "data" / "leads.db"))

    main = asyncio.create_task(bot_module.main())
    async with asyncio.timeout(20):
        while len([m for m, _ in telegram.calls if m == "sendMessage"]) < 3 and not main.done():
            await asyncio.sleep(0.02)
    main.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await main
    await server.close()

    texts = telegram.texts()
    assert "Lead Finder" in texts[0] or "Lead Finder" in texts[1]
    assert any("без Claude, бесплатно" in text for text in texts)
    assert "только владелец" in telegram.texts(STRANGER)[0]
    commands = next(f["commands"] for m, f in telegram.calls if m == "setMyCommands")
    assert [c["command"] for c in json.loads(commands)] == [c.command for c in bot_module.BOT_COMMANDS]


# ---------------------------------------------------------------- /about


@without_claude
async def test_about_sets_signature(world):
    world.app.base_settings = replace(world.app.base_settings, about_me="Делаю сайты")
    await world.say("/start")
    assert "/about Меня зовут Иван" in world.telegram.texts()[-1]  # имени нет — бот подсказывает
    await world.say(f"/check {world.sites[0]}")
    lead = world.app.storage.top_leads()[0]

    world.telegram.clear()
    await world.press(f"lead:reply:{lead.id}")
    await world.press(f"lead:offer:{lead.id}")
    assert "задай его один раз: /about" in world.telegram.texts()[0]
    assert all("[Имя]" in text for text in draft_texts(world)) and "[Имя]" in world.telegram.texts()[-1]

    await world.say("/about Меня зовут Олег, делаю <b>сайты</b>. Telegram @oleg_dev")
    text = world.telegram.texts()[-1]
    assert text.startswith("Запомнил.") and "<pre>Олег\n@oleg_dev</pre>" in text and "Имени я не нашёл" not in text
    assert world.app.settings().about_me.startswith("Меня зовут Олег")

    # Старые письма были без имени — бот собирает новые
    world.telegram.clear()
    await world.press(f"lead:reply:{lead.id}")
    await world.press(f"lead:offer:{lead.id}")
    assert all("Олег" in text and "[Имя]" not in text for text in draft_texts(world))
    assert world.telegram.texts()[-1].endswith("Олег\n@oleg_dev") and "задай его" not in world.telegram.texts()[0]

    await world.say("/about")
    text = world.telegram.texts()[-1]
    assert "&lt;b&gt;сайты&lt;/b&gt;" in text and "Поменять: /about" in text
    await world.say("/start")
    assert "Чтобы письма были с твоим именем" not in world.telegram.texts()[-1]

    await world.say("/about " + "очень длинно " * 200)
    assert "Слишком длинно" in world.telegram.texts()[-1]
    assert world.app.settings().about_me.startswith("Меня зовут Олег")  # прежний текст на месте

    await world.say("/about сайты и боты")
    assert "Имени я не нашёл" in world.telegram.texts()[-1]
    await world.say("/about reset")
    assert world.app.settings().about_me == "Делаю сайты"


async def test_about_is_for_owner_only(world):
    await world.say("/start")
    await world.say("/about Меня зовут Чужой", STRANGER)
    assert "только владелец" in world.telegram.texts(STRANGER)[-1]
    assert world.app.settings().about_me == "Я Иван, делаю сайты"


async def test_about_reaches_claude(world):
    await world.say("/start")
    await world.say("/about Меня зовут Олег")
    await world.say(f"/check {world.sites[0]}")
    await world.press(f"lead:reply:{world.app.storage.top_leads()[0].id}")
    assert world.claude.about_me == ["Меня зовут Олег"]


def test_release_memory_is_safe():
    bot_module.release_memory()  # на Linux отдаёт память системе, в других системах просто ничего не делает

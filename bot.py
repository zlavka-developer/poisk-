"""Lead Finder — Telegram-бот, который ищет клиентов для веб-разработчика.

Берёт компании выбранного города из 2ГИС, Яндекса и OpenStreetMap, открывает их сайты,
разбирает текст и считает балл от 0 до 100. У кого сайта нет, а есть Instagram, VK или
Telegram (часто это мастера: маникюр, ресницы, брови), бот читает шапку профиля и ищет
«пишите в директ», «запись в лс» и т. п. Горячих клиентов бот сразу присылает в Telegram.
Компаниям бот не пишет: он готовит черновики, а решает и отправляет человек.

Сайты разбирает и черновики пишет Claude, если задан его ключ. Без ключа бот тоже работает:
сайты разбирает код по правилам (rules.py), а черновики собираются из шаблонов (letters.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import datetime
import gc
import logging
import os
import re
import sys
from collections.abc import Awaitable
from dataclasses import dataclass, field, replace
from typing import TypeVar

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart, Filter
from aiogram.types import BotCommand, CallbackQuery, LinkPreviewOptions, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

import cards
from analysis import AnalysisError, Analyst, claude_configured
from cards import LeadAction, e
from letters import NO_NAME, parse_author
from pipeline import LeadFinder, RunStats
from rules import Rules
from settings import KNOWN_SOURCES, ScoringConfig, Settings, clean_list, load_scoring, load_settings
from site_check import SiteFetcher, make_session
from social import NETWORK_TITLES, SocialReader, parse_social_url
from sources import OsmSource, Source, TwoGisSource, YandexSource, is_own_site, normalize_url, site_domain
from storage import IN_WORK, NEW, REJECTED, Lead, Storage, now

log = logging.getLogger("lead-finder")

URL_RE = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[^\W\d_]{2,}(?::\d+)?(?:/\S*)?", re.UNICODE)

START_TEXT = """\
Привет! Я <b>Lead Finder</b> — ищу клиентов для веб-разработчика.

Как я работаю:
1. Беру компании твоего города из 2ГИС, Яндекса и OpenStreetMap.
2. Открываю их сайты и проверяю: мобильная версия, формы заявок, онлайн-запись, HTTPS, скорость…
3. Разбираю текст сайта и считаю балл от 0 до 100: чем он выше, тем нужнее компании твоя помощь.
4. У кого сайта нет, а есть Instagram, VK или Telegram (часто это мастера: маникюр, ресницы, брови), читаю шапку профиля. «Пишите в директ», «запись в лс», WhatsApp — значит, им нужна онлайн-запись или бот.
5. Горячих клиентов сразу присылаю сюда: что не так и что им предложить.

Компаниям я не пишу. По кнопке «Отклик» подготовлю 3 черновика, а решаешь и отправляешь ты.

<b>Команды</b>
/search — найти клиентов сейчас
/check сайт.ru — проверить сайт или профиль Instagram, VK, Telegram (можно просто прислать ссылку)
/leads — лучшие найденные клиенты
/city Казань — город поиска
/categories — категории бизнеса
/about — твоё имя и контакты для писем
/settings — все настройки
/stop — остановить поиск"""

ABOUT_EXAMPLE = "/about Меня зовут Иван, делаю сайты и Telegram-ботов. Telegram @ivan"
ABOUT_LIMIT = 1000  # символов: этого хватит, чтобы рассказать о себе

BOT_COMMANDS = [
    BotCommand(command="search", description="Найти клиентов сейчас"),
    BotCommand(command="check", description="Проверить сайт или профиль"),
    BotCommand(command="leads", description="Лучшие найденные клиенты"),
    BotCommand(command="city", description="Город поиска"),
    BotCommand(command="categories", description="Категории бизнеса"),
    BotCommand(command="about", description="Имя и контакты для писем"),
    BotCommand(command="settings", description="Настройки"),
    BotCommand(command="stop", description="Остановить поиск"),
    BotCommand(command="help", description="Как пользоваться ботом"),
]


@dataclass
class App:
    storage: Storage
    finder: LeadFinder
    analyst: Analyst
    base_settings: Settings
    scoring: ScoringConfig
    admin_ids: set[int] = field(default_factory=set)
    sources_ready: dict[str, bool] = field(default_factory=dict)
    search_task: asyncio.Task | None = None
    locks: dict[int, asyncio.Lock] = field(default_factory=dict)

    def settings(self) -> Settings:
        """Настройки из settings.yaml, поверх — то, что задано командами /city, /categories и /about."""
        city = self.storage.get_setting("city")
        categories = self.storage.get_setting("categories")
        about_me = self.storage.get_setting("about_me")
        return replace(
            self.base_settings,
            city=self.base_settings.city if city is None else city,
            categories=list(self.base_settings.categories) if categories is None else categories,
            about_me=self.base_settings.about_me if about_me is None else about_me,
        )

    def owners(self) -> set[int]:
        if self.admin_ids:
            return set(self.admin_ids)
        owner = self.storage.get_setting("owner_id")
        return {int(owner)} if owner else set()

    def is_owner(self, user_id: int) -> bool:
        return user_id in self.owners()

    def lock(self, lead_id: int) -> asyncio.Lock:
        return self.locks.setdefault(lead_id, asyncio.Lock())

    @property
    def searching(self) -> bool:
        return self.search_task is not None and not self.search_task.done()


class OwnerOnly(Filter):
    async def __call__(self, event: Message | CallbackQuery, app: App) -> bool:
        return event.from_user is not None and app.is_owner(event.from_user.id)


async def send_card(bot: Bot, chat_id: int, lead: Lead) -> None:
    await bot.send_message(chat_id, cards.lead_card(lead), reply_markup=cards.lead_keyboard(lead))


# ---------------------------------------------------------------- поиск


def release_memory() -> None:
    """Поиск разбирает много страниц. Потом память уже не нужна, но Python сам не отдаёт её
    системе, и Railway продолжал бы брать за неё деньги до перезапуска. Отдаём явно."""
    gc.collect()
    with contextlib.suppress(OSError, AttributeError):  # не Linux — ничего страшного
        ctypes.CDLL("libc.so.6").malloc_trim(0)


def rotate_categories(app: App, settings: Settings) -> tuple[Settings, int]:
    """Каждый поиск начинается с категории, до которой не дошёл прошлый: так по очереди проверяются все."""
    categories = settings.categories
    if not categories:
        return settings, 0
    cursor = app.storage.get_setting("category_cursor", 0)
    start = cursor % len(categories) if isinstance(cursor, int) else 0
    return replace(settings, categories=categories[start:] + categories[:start]), start


async def run_search(app: App, bot: Bot, *, status: Message | None = None, manual: bool = False) -> RunStats | None:
    settings = app.settings()
    run_settings, start = rotate_categories(app, settings)
    chats = sorted(app.owners())

    async def notify(lead: Lead) -> None:
        for chat_id in chats:
            await send_card(bot, chat_id, lead)

    async def progress(text: str) -> None:
        if status is not None:
            with contextlib.suppress(TelegramBadRequest):
                await status.edit_text(text)

    try:
        stats = await app.finder.run(run_settings, notify, progress)
    except asyncio.CancelledError:
        for chat_id in chats:
            with contextlib.suppress(Exception):
                await bot.send_message(chat_id, "⏹ Поиск остановлен. Что успел найти — в /leads")
        raise
    except Exception:
        log.exception("Поиск упал")
        for chat_id in chats:
            with contextlib.suppress(Exception):
                await bot.send_message(chat_id, "❌ Поиск прервался из-за ошибки, подробности в логах бота.")
        return None
    finally:
        app.storage.set_setting("last_run", now())
        release_memory()

    if settings.categories:
        app.storage.set_setting("category_cursor", (start + stats.categories_done) % len(settings.categories))
    if status is not None:
        with contextlib.suppress(TelegramBadRequest):
            await status.delete()
    # Автопоиск без находок и ошибок не беспокоит
    if manual or stats.notified or stats.stopped or stats.errors:
        summary = cards.run_summary(settings.city, stats, settings.notify_min_score)
        for chat_id in chats:
            try:
                await bot.send_message(chat_id, summary)
            except Exception:
                log.exception("Не получилось отправить итог поиска")
    return stats


async def scheduler(app: App, bot: Bot, first_delay: float = 30) -> None:
    """Автопоиск раз в search_interval_hours часов."""
    await asyncio.sleep(first_delay)
    while True:
        delay = 3600.0
        try:
            settings = app.settings()
            hours = settings.search_interval_hours
            if hours > 0 and settings.city and app.owners() and not app.searching:
                last = app.storage.get_setting("last_run")
                current = datetime.datetime.now(datetime.UTC)
                due = datetime.datetime.fromisoformat(last) + datetime.timedelta(hours=hours) if last else current
                wait = (due - current).total_seconds()
                if wait <= 0:
                    log.info("Автопоиск клиентов: %s", settings.city)
                    app.search_task = asyncio.create_task(run_search(app, bot))
                else:
                    delay = min(delay, max(wait, 60))
        except Exception:
            log.exception("Ошибка в расписании автопоиска")
        await asyncio.sleep(delay)


# ---------------------------------------------------------------- команды


async def cmd_start(message: Message, app: App) -> None:
    user = message.from_user
    if user is None:
        return
    if not app.owners():
        app.storage.set_setting("owner_id", user.id)
        log.info("Владелец бота: id %s (@%s)", user.id, user.username)
    if not app.is_owner(user.id):
        await message.answer("Это личный бот для поиска клиентов, пользоваться им может только владелец.")
        return
    settings = app.settings()
    text = START_TEXT
    if not settings.city:
        text += "\n\nДля начала укажи город: /city Казань"
    if not parse_author(settings.about_me).name:
        text += f"\n\nЧтобы письма были с твоим именем, напиши: {ABOUT_EXAMPLE}"
    await message.answer(text)


async def cmd_help(message: Message) -> None:
    await message.answer(START_TEXT)


async def cmd_city(message: Message, command: CommandObject, app: App) -> None:
    city = " ".join((command.args or "").split())
    if not city:
        current = app.settings().city
        await message.answer(
            f"Город поиска: <b>{e(current) if current else 'не задан'}</b>\nПоменять: /city Казань"
        )
        return
    app.storage.set_setting("city", city)
    await message.answer(f"Город поиска: <b>{e(city)}</b>\nНайти клиентов прямо сейчас — /search")


async def cmd_categories(message: Message, command: CommandObject, app: App) -> None:
    args = (command.args or "").strip()
    current = app.settings().categories
    if not args:
        await message.answer(
            f"<b>Категории ({len(current)})</b>\n"
            + "\n".join(f"• {e(c)}" for c in current)
            + "\n\nЗаменить: /categories Стоматология, Автосервис, Кафе"
            "\nДобавить: /categories + Пекарня, Ветклиника"
            "\nУбрать: /categories - Кафе"
            "\nКак в settings.yaml: /categories reset"
        )
        return
    if args.lower() == "reset":
        app.storage.set_setting("categories", None)
        new = app.settings().categories
    elif args.startswith("+"):
        new = clean_list(current + clean_list(args[1:]))
    elif args.startswith("-"):
        remove = {c.lower() for c in clean_list(args[1:])}
        new = [c for c in current if c.lower() not in remove]
    else:
        new = clean_list(args)
    if not new:
        await message.answer("Должна остаться хотя бы одна категория.")
        return
    if args.lower() != "reset":
        app.storage.set_setting("categories", new)
    await message.answer(f"<b>Категории ({len(new)})</b>: {e(', '.join(new))}")


async def cmd_about(message: Message, command: CommandObject, app: App) -> None:
    """Имя и контакты для писем. Личное хранится в базе бота, а не в файле с настройками в репозитории."""
    text = (command.args or "").strip()
    if len(text) > ABOUT_LIMIT:
        await message.answer(f"Слишком длинно: {len(text)} символов, а нужно до {ABOUT_LIMIT}. Хватит имени, контактов и пары слов о себе.")
        return
    if text:
        app.storage.set_setting("about_me", None if text.lower() == "reset" else text)
        app.storage.forget_texts()  # в готовых письмах старая подпись
    author = parse_author(app.settings().about_me)
    lines = ["Запомнил." if text else f"<b>О тебе</b>\n{e(app.settings().about_me or 'пока ничего не написано')}"]
    lines.append(f"\nПисьма подпишу так:\n<pre>{e(author.signature)}</pre>")
    if not author.name:
        lines.append(f"Имени я не нашёл, поэтому в письмах останется {NO_NAME}.")
    if not text or not author.name:
        lines.append(f"Поменять: {ABOUT_EXAMPLE}")
    await message.answer("\n".join(lines))


async def cmd_settings(message: Message, app: App) -> None:
    await message.answer(cards.settings_text(app.settings(), app.sources_ready, app.analyst.about))


async def cmd_search(message: Message, bot: Bot, app: App) -> None:
    if app.searching:
        await message.answer("Поиск уже идёт. Остановить — /stop")
        return
    settings = app.settings()
    if not settings.city:
        await message.answer("Сначала укажи город: /city Казань")
        return
    status = await message.answer(
        f"🔎 Ищу клиентов: {e(settings.city)}, категорий — {len(settings.categories)}. "
        "Карточки горячих клиентов пришлю сразу, как найду."
    )
    app.search_task = asyncio.create_task(run_search(app, bot, status=status, manual=True))


async def cmd_stop(message: Message, app: App) -> None:
    if not app.searching or app.search_task is None:
        await message.answer("Поиск сейчас не идёт.")
        return
    app.search_task.cancel()
    await message.answer("Останавливаю поиск…")


async def cmd_leads(message: Message, app: App) -> None:
    stats = app.storage.stats()
    text = cards.leads_list(app.storage.top_leads(15))
    text += (
        f"\n\nВсего проверено сайтов и профилей: {stats['total']} · 🔥 {stats['hot']} · 🌤 {stats['warm']}"
        f" · ❄️ {stats['cold']} · в работе: {stats['in_work']}"
    )
    await message.answer(text)


async def cmd_open_lead(message: Message, app: App) -> None:
    match = re.match(r"^/lead_(\d+)", message.text or "")
    lead = app.storage.get_lead(int(match.group(1))) if match else None
    if lead is None:
        await message.answer("Не нашёл такого клиента. Список — /leads")
        return
    await send_card(message.bot, message.chat.id, lead)


async def check_profile(message: Message, app: App, url: str, network: str, username: str) -> None:
    status = await message.answer(f"🔎 Смотрю профиль {NETWORK_TITLES[network]} @{e(username)}…")
    try:
        lead = await app.finder.check_social(url, city=app.settings().city)
    except Exception:
        log.exception("Не получилось проверить профиль %s", url)
        await status.edit_text("❌ Не получилось проверить профиль, подробности в логах бота.")
        return
    with contextlib.suppress(TelegramBadRequest):
        await status.delete()
    await send_card(message.bot, message.chat.id, lead)


async def check_url(message: Message, app: App, raw: str) -> None:
    words = raw.split()
    url = normalize_url(words[0]) if words else ""
    if not url:
        await message.answer("Пришли адрес сайта или профиля, например: /check example.ru или /check instagram.com/имя")
        return
    if social := parse_social_url(url):
        await check_profile(message, app, url, *social)
        return
    if not is_own_site(url):
        await message.answer(
            "Это страница справочника, соцсети или сервиса записи, а не сайт компании. "
            "Профили Instagram, VK и Telegram присылай ссылкой на сам профиль, например instagram.com/имя"
        )
        return
    status = await message.answer(f"🔎 Проверяю {e(site_domain(url))}… Обычно это занимает до минуты.")
    try:
        lead = await app.finder.check_one(url, city=app.settings().city)
    except AnalysisError as err:
        await status.edit_text(f"😔 Не получилось разобрать сайт: {e(err)}")
        return
    except Exception:
        log.exception("Не получилось проверить %s", url)
        await status.edit_text("❌ Не получилось проверить сайт, подробности в логах бота.")
        return
    with contextlib.suppress(TelegramBadRequest):
        await status.delete()
    await send_card(message.bot, message.chat.id, lead)


async def cmd_check(message: Message, command: CommandObject, app: App) -> None:
    await check_url(message, app, command.args or "")


async def on_text(message: Message, app: App) -> None:
    match = URL_RE.search(message.text or "")
    if not match:
        await message.answer("Пришли ссылку на сайт или профиль Instagram, VK, Telegram — проверю. Все команды — /help")
        return
    await check_url(message, app, match.group(0))


async def on_stranger(message: Message) -> None:
    await message.answer("Это личный бот для поиска клиентов, пользоваться им может только владелец.")


async def on_stranger_callback(callback: CallbackQuery) -> None:
    await callback.answer("Нет доступа", show_alert=True)


# ---------------------------------------------------------------- кнопки под карточкой

STATUS_ACTIONS = {
    "work": (IN_WORK, "Взял в работу"),
    "unwork": (NEW, "Убрал из работы"),
    "reject": (REJECTED, "Убрал: не подходит"),
    "restore": (NEW, "Вернул"),
}


T = TypeVar("T")


async def wait_for_text(bot: Bot, chat_id: int, app: App, what: str, request: Awaitable[T]) -> T | None:
    """Пока Claude пишет, в чате висит «⏳ Claude пишет…». Шаблон готов сразу — там сообщение ни к чему."""
    if not app.analyst.name:
        return await request
    status = await bot.send_message(chat_id, f"⏳ {app.analyst.name} пишет {what}…")
    try:
        result = await request
    except AnalysisError as err:
        await status.edit_text(f"😔 Не получилось написать {what}: {e(err)}")
        return None
    with contextlib.suppress(TelegramBadRequest):
        await status.delete()
    return result


async def send_drafts(bot: Bot, chat_id: int, app: App, lead: Lead, fresh: bool) -> None:
    drafts = lead.drafts
    if fresh or not drafts:
        request = app.analyst.outreach_drafts(lead.context(), app.settings().about_me)
        result = await wait_for_text(bot, chat_id, app, "3 варианта отклика", request)
        if result is None:
            return
        drafts = [draft.model_dump() for draft in result]
        if lead.id is not None:
            app.storage.save_drafts(lead.id, drafts)
    await bot.send_message(chat_id, cards.drafts_intro(lead, drafts))
    for number, draft in enumerate(drafts, 1):
        markup = None
        if number == len(drafts) and lead.id is not None:
            kb = InlineKeyboardBuilder()
            kb.button(text="🔄 Другие варианты", callback_data=LeadAction(action="reply_new", id=lead.id))
            kb.button(text="📄 Предложение", callback_data=LeadAction(action="offer", id=lead.id))
            markup = kb.as_markup()
        await bot.send_message(chat_id, cards.draft_text(number, draft), reply_markup=markup)


async def send_proposal(bot: Bot, chat_id: int, app: App, lead: Lead, fresh: bool) -> None:
    text = lead.proposal
    if fresh or not text:
        request = app.analyst.proposal(lead.context(), app.settings().about_me)
        text = await wait_for_text(bot, chat_id, app, "коммерческое предложение", request)
        if not text:
            return
        if lead.id is not None:
            app.storage.save_proposal(lead.id, text)
    await bot.send_message(
        chat_id,
        f"📄 <b>Коммерческое предложение для «{e(lead.name)}»</b>\n"
        "Проверь сроки, впиши цены вместо [стоимость] и отправь сам.",
    )
    parts = cards.split_message(text, 3500)
    for number, part in enumerate(parts, 1):
        markup = None
        # Шаблон предложения один, поэтому переписать его может только Claude
        if number == len(parts) and lead.id is not None and app.analyst.name:
            kb = InlineKeyboardBuilder()
            kb.button(text="🔄 Переписать", callback_data=LeadAction(action="offer_new", id=lead.id))
            markup = kb.as_markup()
        await bot.send_message(chat_id, e(part), reply_markup=markup)


async def on_lead_action(callback: CallbackQuery, callback_data: LeadAction, bot: Bot, app: App) -> None:
    lead = app.storage.get_lead(callback_data.id)
    if lead is None or lead.id is None:
        await callback.answer("Не нашёл этого клиента в базе", show_alert=True)
        return
    action = callback_data.action
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id

    if action in STATUS_ACTIONS:
        status, answer = STATUS_ACTIONS[action]
        app.storage.set_status(lead.id, status)
        lead.status = status
        if isinstance(callback.message, Message):
            with contextlib.suppress(TelegramBadRequest):
                await callback.message.edit_text(cards.lead_card(lead), reply_markup=cards.lead_keyboard(lead))
        await callback.answer(answer)
        return

    if action == "why":
        await callback.answer()
        await bot.send_message(chat_id, cards.breakdown_text(lead, app.scoring.hot, app.scoring.warm))
        return

    if action in ("reply", "reply_new", "offer", "offer_new"):
        lock = app.lock(lead.id)
        if lock.locked():
            await callback.answer("Уже пишу, подожди немного…")
            return
        await callback.answer()
        async with lock:
            if action.startswith("reply"):
                await send_drafts(bot, chat_id, app, lead, fresh=action == "reply_new")
            else:
                await send_proposal(bot, chat_id, app, lead, fresh=action == "offer_new")
        return

    await callback.answer()


# ---------------------------------------------------------------- сборка


def build_dispatcher(app: App) -> Dispatcher:
    public = Router(name="public")
    public.message.register(cmd_start, CommandStart())

    owner = Router(name="owner")
    owner.message.filter(OwnerOnly())
    owner.callback_query.filter(OwnerOnly())
    owner.message.register(cmd_help, Command("help"))
    owner.message.register(cmd_search, Command("search"))
    owner.message.register(cmd_stop, Command("stop"))
    owner.message.register(cmd_check, Command("check"))
    owner.message.register(cmd_city, Command("city"))
    owner.message.register(cmd_categories, Command("categories"))
    owner.message.register(cmd_about, Command("about"))
    owner.message.register(cmd_settings, Command("settings"))
    owner.message.register(cmd_leads, Command("leads"))
    owner.message.register(cmd_open_lead, F.text.regexp(r"^/lead_\d+"))
    owner.message.register(on_text, F.text)
    owner.callback_query.register(on_lead_action, LeadAction.filter())

    strangers = Router(name="strangers")
    strangers.message.register(on_stranger)
    strangers.callback_query.register(on_stranger_callback)

    dp = Dispatcher(app=app)
    dp.include_routers(public, owner, strangers)
    return dp


def build_sources(session: aiohttp.ClientSession, settings: Settings) -> tuple[dict[str, Source], dict[str, bool]]:
    sources: dict[str, Source] = {}
    if key := os.getenv("DGIS_API_KEY"):
        sources["2gis"] = TwoGisSource(session, key)
    if key := os.getenv("YANDEX_API_KEY"):
        sources["yandex"] = YandexSource(session, key)
    sources["osm"] = OsmSource(session, socials=settings.check_socials)
    ready = {name: name in sources for name in KNOWN_SOURCES}
    for name in settings.sources:
        if not ready.get(name):
            log.warning("Источник %s пропускаю: нет ключа API (см. .env.example)", name)
    return sources, ready


def parse_admin_ids(raw: str | None) -> set[int]:
    return {int(part) for part in re.split(r"[,\s]+", raw or "") if part.strip().lstrip("-").isdigit()}


def choose_analyst() -> Analyst:
    """Claude, если доступ к нему задан, иначе — правила и шаблоны: проще, зато без ключа и бесплатно."""
    if claude_configured():
        # Загружаем только здесь: библиотека anthropic занимает около 50 МБ памяти, без ключа она ни к чему
        import claude_ai

        if claude := claude_ai.connect(os.getenv("CLAUDE_MODEL") or ""):
            return claude
    return Rules()


async def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,  # иначе Railway помечает все строки лога как ошибки
    )
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise SystemExit("Не задан BOT_TOKEN (токен от @BotFather). См. .env.example")

    analyst = choose_analyst()
    settings = load_settings()
    scoring = load_scoring()
    storage = Storage(os.getenv("DB_PATH") or "data/leads.db")
    api_session = aiohttp.ClientSession()
    site_session = make_session()
    sources, ready = build_sources(api_session, settings)
    fetcher = SiteFetcher(site_session)
    finder = LeadFinder(
        storage=storage,
        fetcher=fetcher,
        analyst=analyst,
        scoring=scoring,
        sources=sources,
        social=SocialReader(fetcher),
    )
    app = App(
        storage=storage,
        finder=finder,
        analyst=analyst,
        base_settings=settings,
        scoring=scoring,
        admin_ids=parse_admin_ids(os.getenv("ADMIN_IDS")),
        sources_ready=ready,
    )
    bot = Bot(
        token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview=LinkPreviewOptions(is_disabled=True)),
    )
    dp = build_dispatcher(app)
    scheduler_task = asyncio.create_task(scheduler(app, bot))
    try:
        me = await bot.get_me()
        log.info("Бот @%s запущен. %s", me.username, analyst.about)
        if not app.owners():
            log.info("Владелец ещё не задан: им станет тот, кто первым отправит боту /start")
        await bot.set_my_commands(BOT_COMMANDS)
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot)
    finally:
        scheduler_task.cancel()
        if app.search_task is not None:
            app.search_task.cancel()
        await api_session.close()
        await site_session.close()
        await analyst.close()
        await bot.session.close()
        storage.close()


if __name__ == "__main__":
    asyncio.run(main())

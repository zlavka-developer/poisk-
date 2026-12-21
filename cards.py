"""Тексты сообщений и кнопки бота."""

from __future__ import annotations

import html
import re
from urllib.parse import urlsplit

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from letters import NO_NAME, parse_author
from pipeline import RunStats
from scoring import CRITERIA_TITLES, SOCIAL_BOOKING_TITLES, TIER_TITLES, followers_text
from settings import Settings
from storage import IN_WORK, REJECTED, Lead

TIER_EMOJI = {"hot": "🔥", "warm": "🌤", "cold": "❄️", "error": "⚠️"}
MESSAGE_LIMIT = 4000  # Telegram принимает до 4096 символов


class LeadAction(CallbackData, prefix="lead"):
    action: str
    id: int


def e(text: object) -> str:
    return html.escape(str(text), quote=False)


def _display_url(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or url).removeprefix("www.")
    path = parts.path.rstrip("/")
    return host + (path if path and len(path) < 30 else "")


def pretty_phone(phone: str) -> str:
    """+78431234567 → +7 (843) 123-45-67. Уже оформленные номера не трогаем."""
    raw = phone.strip()
    if not re.fullmatch(r"\+?[78]\d{10}", raw):
        return raw
    digits = raw.lstrip("+")
    return f"+7 ({digits[1:4]}) {digits[4:7]}-{digits[7:9]}-{digits[9:]}"


NETWORK_TITLES = {"instagram": "Instagram", "vk": "VK", "telegram": "Telegram"}


def _lead_contacts(lead: Lead, lines: list[str]) -> None:
    company = lead.company
    check = lead.data.get("check") or {}
    phones = company.get("phones") or check.get("phones") or []
    if not phones and lead.profile.get("phone"):
        phones = [lead.profile["phone"]]
    if phones:
        lines.append(f"📞 {e(pretty_phone(phones[0]))}")
    address = ", ".join(filter(None, [lead.city, company.get("address")]))
    if address:
        lines.append(f"📍 {e(address)}")


def _tail(lead: Lead, lines: list[str]) -> None:
    if lead.problems:
        lines += ["", "<b>Выявленные проблемы:</b>"] + [f"• {e(p)}" for p in lead.problems[:5]]
    lines += ["", f"<b>Коммерческий потенциал: {lead.score}/100</b> • {TIER_TITLES.get(lead.tier, '')}"]
    if lead.offers:
        lines += ["", "<b>Что предложить:</b>"] + [f"{i}. {e(o)}" for i, o in enumerate(lead.offers[:3], 1)]


def _status(lead: Lead, lines: list[str]) -> None:
    if lead.status == IN_WORK:
        lines += ["", "✅ <b>В работе</b>"]
    elif lead.status == REJECTED:
        lines += ["", "🙈 Не подходит"]


def social_card(lead: Lead) -> str:
    """Карточка компании без сайта: профиль в соцсети и что написано в его шапке."""
    profile = lead.profile
    booking = lead.booking
    network = NETWORK_TITLES.get(profile.get("network"), "соцсеть")
    promising = lead.tier in ("hot", "warm")
    method = booking.get("method") or "unknown"
    if method in ("direct", "messages"):
        subtitle = "без сайта, запись через директ" if method == "direct" else "без сайта, запись в личку"
    else:
        subtitle = f"без сайта, только {network}"
    title = "Найден потенциальный клиент" if promising else "Профиль проверен"
    lines = [f"{TIER_EMOJI.get(lead.tier, '')} <b>{title}</b> — {e(subtitle)}", ""]
    industry = lead.category
    name_line = f"<b>{e(lead.name)}</b>"
    if industry and industry.lower() not in lead.name.lower():
        name_line += f" · {e(industry)}"
    lines.append(name_line)
    followers = followers_text(profile.get("followers"))
    lines.append(
        f'📱 {network}: <a href="{html.escape(lead.url)}">{e(_display_url(lead.url))}</a>'
        + (f" · {e(followers)}" if followers else "")
    )
    _lead_contacts(lead, lines)
    bio = "\n".join(" ".join(line.split()) for line in str(profile.get("bio") or "").splitlines() if line.strip())
    if bio:
        if len(bio) > 300:
            bio = bio[:300].rsplit(" ", 1)[0] + "…"
        lines += ["", "<b>В шапке профиля:</b>", f"<i>{e(bio)}</i>"]
    elif profile.get("ok"):
        lines += ["", "Шапка профиля пустая."]
    else:
        reason = profile.get("error") or "профиль не открылся"
        lines += ["", f"Шапку профиля прочитать не удалось: {e(reason)}. Открой профиль по ссылке сам."]
    lines += ["", f"Запись: {e(SOCIAL_BOOKING_TITLES.get(method, method)) if profile.get('ok') else 'неизвестно'}"]
    _tail(lead, lines)
    _status(lead, lines)
    return "\n".join(lines)


def lead_card(lead: Lead) -> str:
    if lead.kind == "social":
        return social_card(lead)
    observations = lead.observations
    if lead.tier == "error":
        return (
            f"⚠️ <b>Сайт не удалось проверить</b>\n\n"
            f"<b>{e(lead.name)}</b>\n"
            f'🌐 <a href="{html.escape(lead.url)}">{e(_display_url(lead.url))}</a>\n\n'
            f"Причина: {e(lead.error)}"
        )

    title = "Найден потенциальный клиент" if lead.tier in ("hot", "warm") else "Сайт проверен"
    lines = [f"{TIER_EMOJI.get(lead.tier, '')} <b>{title}</b>", ""]
    industry = observations.get("industry") or lead.category
    name_line = f"<b>{e(lead.name)}</b>"
    if industry and industry.lower() not in lead.name.lower():
        name_line += f" · {e(industry)}"
    lines.append(name_line)
    lines.append(f'🌐 <a href="{html.escape(lead.url)}">{e(_display_url(lead.url))}</a>')
    _lead_contacts(lead, lines)

    lines += [
        "",
        f"Оценка сайта: <b>{lead.site_score}/100</b>",
        f"Мобильная версия: <b>{lead.mobile_score}/100</b>",
    ]
    _tail(lead, lines)
    if observations.get("summary"):
        lines += ["", f"<i>{e(observations['summary'])}</i>"]
    _status(lead, lines)
    return "\n".join(lines)


def lead_keyboard(lead: Lead) -> InlineKeyboardMarkup | None:
    if lead.id is None or lead.tier == "error":
        return None
    kb = InlineKeyboardBuilder()
    if lead.status == REJECTED:
        kb.button(text="↩️ Вернуть", callback_data=LeadAction(action="restore", id=lead.id))
        kb.button(text="📊 Разбор балла", callback_data=LeadAction(action="why", id=lead.id))
        kb.adjust(2)
        return kb.as_markup()
    kb.button(text="✉️ Отклик", callback_data=LeadAction(action="reply", id=lead.id))
    kb.button(text="📄 Предложение", callback_data=LeadAction(action="offer", id=lead.id))
    if lead.status == IN_WORK:
        kb.button(text="✅ В работе", callback_data=LeadAction(action="unwork", id=lead.id))
    else:
        kb.button(text="🛠 В работу", callback_data=LeadAction(action="work", id=lead.id))
    kb.button(text="📊 Разбор балла", callback_data=LeadAction(action="why", id=lead.id))
    kb.button(text="🙈 Не подходит", callback_data=LeadAction(action="reject", id=lead.id))
    kb.adjust(3, 2)
    return kb.as_markup()


def breakdown_text(lead: Lead, hot: int, warm: int) -> str:
    lines = [f"📊 <b>Разбор балла: {e(lead.name)} — {lead.score}/100</b>", ""]
    for key, item in (lead.data.get("breakdown") or {}).items():
        points = item["points"]
        points_text = f"{points:.0f}" if float(points).is_integer() else f"{points:.1f}"
        lines.append(f"<b>{e(CRITERIA_TITLES.get(key, key))}: {points_text}/{item['max']:.0f}</b>")
        lines.append(f"{e(item['reason'])}")
    if lead.kind == "social":
        lines += [
            "",
            "Своего сайта нет: балл посчитан по профилю в соцсети и данным справочника.",
            f"{hot}+ — HOT, {warm}+ — WARM.",
        ]
        return "\n".join(lines)
    lines += [
        "",
        f"Оценка сайта {lead.site_score}/100, мобильная версия {lead.mobile_score}/100.",
        f"{hot}+ — HOT, {warm}+ — WARM. Сколько баллов за что — в config/scoring.yaml.",
    ]
    return "\n".join(lines)


def drafts_intro(lead: Lead, drafts: list[dict[str, str]]) -> str:
    where = "в профиль" if lead.kind == "social" else "на сайт"
    lines = [
        f"✉️ <b>Черновики отклика для «{e(lead.name)}»</b>",
        f"Бот ничего не отправляет сам: загляни {where}, проверь, что всё так и есть, "
        "выбери вариант, поправь и отправь от себя.",
    ]
    if any(NO_NAME in draft.get("text", "") for draft in drafts):
        lines.append(f"Чтобы вместо {NO_NAME} сразу было твоё имя, задай его один раз: /about")
    return "\n".join(lines)


def draft_text(number: int, draft: dict[str, str]) -> str:
    approach = draft.get("approach") or ""
    header = f"<b>Вариант {number}</b>" + (f" · {e(approach)}" if approach else "")
    return f"{header}\n<pre>{e(draft.get('text', ''))}</pre>"


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Режет длинный текст на сообщения по абзацам."""
    parts: list[str] = []
    current = ""
    for paragraph in text.split("\n"):
        while len(paragraph) > limit:
            parts.append(paragraph[:limit])
            paragraph = paragraph[limit:]
        candidate = f"{current}\n{paragraph}" if current else paragraph
        if len(candidate) > limit:
            parts.append(current)
            current = paragraph
        else:
            current = candidate
    if current.strip():
        parts.append(current)
    return [p for p in parts if p.strip()]


def leads_list(leads: list[Lead]) -> str:
    if not leads:
        return "Пока нет горячих и тёплых клиентов. Запусти поиск: /search"
    lines = ["<b>Лучшие клиенты</b> (открыть карточку — нажми на команду):", ""]
    for lead in leads:
        mark = "✅ " if lead.status == IN_WORK else ""
        lines.append(
            f"{TIER_EMOJI.get(lead.tier, '')} {lead.score} — {mark}{e(lead.name)} "
            f"({e(_display_url(lead.url))}) /lead_{lead.id}"
        )
    return "\n".join(lines)


def settings_text(settings: Settings, sources_ready: dict[str, bool], analyst: str) -> str:
    source_names = {"2gis": "2ГИС", "yandex": "Яндекс", "osm": "OpenStreetMap"}
    sources = ", ".join(
        f"{source_names.get(s, s)}{'' if sources_ready.get(s) else ' (нет ключа — пропускаю)'}"
        for s in settings.sources
    ) or "не выбраны"
    interval = (
        f"раз в {settings.search_interval_hours:g} ч" if settings.search_interval_hours > 0 else "выключен"
    )
    author = parse_author(settings.about_me)
    return "\n".join(
        [
            "<b>Настройки</b>",
            f"Город: <b>{e(settings.city) if settings.city else 'не задан — /city Казань'}</b>",
            f"Категории ({len(settings.categories)}): {e(', '.join(settings.categories))}",
            f"Источники: {e(sources)}",
            f"Сайтов за поиск: до {settings.max_sites_per_run}, по {settings.companies_per_category} на категорию",
            "Компании без сайта (Instagram, VK, Telegram): "
            + (
                f"проверяю, до {settings.max_socials_per_run} профилей за поиск"
                if settings.check_socials
                else "не проверяю"
            ),
            f"Присылаю клиентов от {settings.notify_min_score} баллов",
            f"Автопоиск: {interval}",
            e(analyst),
            f"Письма подписываю: {e(', '.join([author.name or NO_NAME, *author.contacts]))} — /about",
            "",
            "Город, категории и подпись меняются командами /city, /categories и /about, "
            "остальное — в config/settings.yaml.",
        ]
    )


def run_summary(city: str, stats: RunStats, notify_min_score: int) -> str:
    lines = [f"✅ <b>Поиск закончен</b> — {e(city)}"]
    if stats.stopped:
        lines[0] = f"⏹ <b>Поиск остановлен</b> — {e(city)}\nПричина: {e(stats.stopped)}"
    lines += [
        "",
        f"Проверено сайтов: {stats.checked}" + (f" (не удалось проверить: {stats.failed})" if stats.failed else ""),
    ]
    if stats.socials:
        read = stats.socials - stats.socials_unread
        lines.append(f"Профилей без сайта (Instagram, VK, Telegram): {stats.socials}, шапку прочитал у {read}")
    lines += [
        f"🔥 Горячих: {stats.hot} · 🌤 Тёплых: {stats.warm} · ❄️ Холодных: {stats.cold}",
        f"Прислал карточек: {stats.notified} (от {notify_min_score} баллов)",
        f"Пропущено: уже проверенных — {stats.skipped_known}, "
        f"{'без сайта и соцсетей' if stats.socials_checked else 'без своего сайта'} — {stats.no_site}",
    ]
    if stats.instagram_blocked:
        lines += [
            "",
            "⚠️ Instagram не показал профили без входа в аккаунт, поэтому шапку там прочитать не удалось. "
            "Такие мастера оценены по справочнику — они в /leads, профиль можно открыть по ссылке.",
        ]
    if stats.errors:
        lines += ["", "<b>Ошибки:</b>"] + [f"• {e(err)}" for err in stats.errors[:5]]
        if len(stats.errors) > 5:
            lines.append(f"…и ещё {len(stats.errors) - 5}")
    if not stats.found and not stats.stopped:
        lines += ["", "Новых компаний не нашлось. Добавь категорий (/categories) или поменяй город (/city)."]
    lines += ["", "Все найденные клиенты: /leads"]
    return "\n".join(lines)

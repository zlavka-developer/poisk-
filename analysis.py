"""Кто разбирает сайты и пишет черновики.

Способов два, и для остального кода они одинаковые:
- Claude (claude_ai.py) — если задан ключ Claude API;
- правила и шаблоны (rules.py, letters.py) — если ключа нет: проще, зато бесплатно.

Здесь общее для них: анкета по сайту, черновик, ошибка и проверка, задан ли доступ к Claude.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from site_check import SiteCheck
    from sources import Company


# Анкета по сайту. Описания полей видит Claude (они уходят в запрос), а баллы по ней считает scoring.py
class SiteObservations(BaseModel):
    company_name: str = Field(description="Название компании так, как оно написано на сайте")
    industry: str = Field(description="Сфера бизнеса в одно-два слова, например «стоматология»")
    services: list[str] = Field(description="Основные услуги или товары, до 6 пунктов")
    booking_method: Literal["online", "form", "messenger", "phone_only", "none", "unknown"] = Field(
        description=(
            "Как клиент записывается или заказывает: online — онлайн-запись/бронирование/корзина, "
            "form — через форму заявки, messenger — через мессенджер, phone_only — только по телефону, "
            "none — никак, unknown — непонятно"
        )
    )
    booking_relevant: bool = Field(
        description="Нужна ли в этой сфере онлайн-запись или бронирование (стоматологии и салону — да, юристам и магазину — обычно нет)"
    )
    has_clear_cta: bool = Field(description="Есть ли на сайте понятный призыв к действию: записаться, оставить заявку, купить")
    has_prices: bool = Field(description="Указаны ли цены на услуги или товары")
    repetitive_requests: bool = Field(
        description="Получает ли такой бизнес много однотипных обращений: запись, вопросы о ценах и графике, статус заказа"
    )
    automation_ideas: list[str] = Field(description="Что можно отдать Telegram-боту в этом бизнесе, до 4 пунктов")
    business_scale: Literal["small", "medium", "large", "unknown"] = Field(
        description="Масштаб: small — одна точка или частный мастер, medium — несколько точек или заметная компания, large — крупная сеть"
    )
    commercial_potential: Literal["low", "medium", "high"] = Field(
        description="Насколько вероятно, что компания может и готова заплатить за сайт или бота: средний чек, масштаб, конкуренция в сфере"
    )
    site_outdated: bool = Field(description="Есть ли признаки заброшенности: старые даты, акции, новости, устаревший дизайн по описанию")
    problems: list[str] = Field(description="Проблемы содержания и продаж, которых нет в технической проверке, до 5 пунктов")
    offers: list[str] = Field(description="3 доработки, которые стоит предложить в первую очередь")
    contact_person: str = Field(description="Имя руководителя или владельца, если оно есть на сайте, иначе пустая строка")
    confidence: Literal["low", "medium", "high"] = Field(description="Насколько уверен в выводах: low, если текста мало")
    summary: str = Field(description="1–2 предложения: чем занимается компания и что главное заметил на сайте")


class OutreachDraft(BaseModel):
    approach: str = Field(description="Подход в 1–3 словах, например «Через проблему»")
    text: str = Field(description="Готовый текст сообщения")


class AnalysisError(Exception):
    """Разобрать сайт или написать текст не получилось (сеть, лимиты, отказ)."""

    fatal = False  # True — дальше пробовать бессмысленно, поиск надо остановить


class Analyst(Protocol):
    """Тот, кто читает сайты и пишет черновики: Claude или Rules."""

    name: str  # «Claude» — тогда бот пишет «⏳ Claude пишет…»; пусто — шаблон готов сразу
    about: str  # строка для /settings и лога

    async def analyze_site(self, company: Company, check: SiteCheck) -> SiteObservations: ...

    async def outreach_drafts(self, lead: dict[str, Any], about_me: str) -> list[OutreachDraft]: ...

    async def proposal(self, lead: dict[str, Any], about_me: str) -> str: ...

    async def close(self) -> None: ...


# Любой из этих переменных достаточно, чтобы библиотека anthropic попробовала войти
CLAUDE_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_PROFILE",
    "ANTHROPIC_CONFIG_DIR",
    "ANTHROPIC_FEDERATION_RULE_ID",
)


def claude_configured() -> bool:
    """Задан ли доступ к Claude: ключ в переменных окружения или вход командой `ant auth login`.

    Библиотеку anthropic ради этой проверки не загружаем: она занимает около 50 МБ памяти.
    """
    if any((os.getenv(name) or "").strip() for name in CLAUDE_VARIABLES):
        return True
    if sys.platform == "win32":
        base = Path(os.getenv("APPDATA") or Path.home() / "AppData" / "Roaming")
        return (base / "Anthropic").is_dir()
    return (Path.home() / ".config" / "anthropic").is_dir()

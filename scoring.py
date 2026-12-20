"""Код — считает. Баллы по правилам из config/scoring.yaml.

1. «Оценка сайта» и «Мобильная версия» (0–100) — по технической проверке (site_check.py).
2. Итоговый балл клиента (0–100) — сумма шести критериев. Каждый критерий здесь
   считается долей от 0 до 1 и умножается на свой максимум из max_points.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from claude_ai import SiteObservations
from settings import ScoringConfig
from site_check import SiteCheck

CRITERIA_TITLES = {
    "website_improvement": "Сайту нужна доработка",
    "telegram_automation": "Есть что автоматизировать в Telegram",
    "commercial": "Платёжеспособность",
    "identified_need": "Найдены конкретные проблемы",
    "contact": "Есть как связаться",
    "data_confidence": "Данным можно верить",
}

TIER_TITLES = {"hot": "HOT", "warm": "WARM", "cold": "COLD"}


@dataclass
class Problem:
    text: str
    offer: str  # что предложить, если проблема есть
    major: bool = True


@dataclass
class ScoreResult:
    site_score: int
    mobile_score: int
    total: int
    tier: str
    breakdown: dict[str, dict[str, Any]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    offers: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _speed(seconds: float) -> float:
    if seconds <= 0:
        return 0.0
    if seconds <= 2:
        return 1.0
    if seconds <= 4:
        return 0.5
    return 0.0


def _weighted(weights: dict[str, float], passed: dict[str, float]) -> int:
    total = sum(weights.values()) or 1
    got = sum(weights.get(key, 0) * share for key, share in passed.items())
    return round(100 * got / total)


def site_score(check: SiteCheck, cfg: ScoringConfig, booking_relevant: bool = True) -> int:
    if not check.ok:
        return 0
    passed = {
        "https": 1.0 if check.https and check.ssl_valid else 0.0,
        "mobile": 1.0 if check.mobile_viewport else 0.0,
        "forms": 1.0 if check.lead_capture else 0.0,
        "cta": 1.0 if check.cta else 0.0,
        "contacts": 1.0 if check.phones or check.emails else 0.0,
        "online_booking": 1.0 if check.booking or not booking_relevant else 0.0,
        "messengers": 1.0 if {"telegram", "whatsapp", "max"} & set(check.messengers) else 0.0,
        "speed": _speed(check.seconds),
        "seo": (0.5 if check.title else 0.0) + (0.5 if check.description else 0.0),
        "robots_txt": 1.0 if check.robots_txt else 0.0,
        "analytics": 1.0 if check.analytics else 0.0,
    }
    return _weighted(cfg.site_checks, passed)


def mobile_score(check: SiteCheck, cfg: ScoringConfig) -> int:
    if not check.ok:
        return 0
    size = check.html_bytes
    passed = {
        "viewport": 1.0 if check.mobile_viewport else 0.0,
        "responsive_css": 1.0 if check.responsive_css else 0.0,
        "tel_links": 1.0 if check.tel_links else 0.0,
        "speed": _speed(check.seconds),
        "light_page": 1.0 if size < 300_000 else 0.5 if size < 1_000_000 else 0.0,
    }
    return _weighted(cfg.mobile_checks, passed)


def technical_problems(check: SiteCheck, booking_relevant: bool, this_year: int) -> list[Problem]:
    """Проблемы, которые нашёл код, от самых важных к мелким."""
    problems: list[Problem] = []
    if not check.viewport:
        problems.append(Problem("нет meta viewport", "Улучшение мобильной версии"))
    elif not check.mobile_viewport:
        problems.append(Problem("сайт не подстраивается под ширину телефона", "Улучшение мобильной версии"))
    if not check.lead_capture and not check.cta:
        problems.append(Problem("нет призывов к действию и форм", "Оптимизация конверсии"))
    elif not check.lead_capture:
        problems.append(Problem("нет формы заявки", "Форма заявки"))
    elif not check.cta:
        problems.append(Problem("нет призывов к действию", "Оптимизация конверсии"))
    if booking_relevant and not check.booking:
        problems.append(Problem("онлайн-запись не обнаружена", "Онлайн-запись"))
    if not check.https:
        problems.append(Problem("сайт работает без HTTPS", "Перевод на HTTPS"))
    elif not check.ssl_valid:
        problems.append(Problem("ошибка SSL-сертификата", "Исправление SSL-сертификата"))
    if check.seconds > 4:
        problems.append(Problem(f"главная грузится {check.seconds:.1f} с", "Ускорение сайта"))
    if not check.phones and not check.emails:
        problems.append(Problem("на сайте не нашлось телефона и почты", "Блок контактов"))
    if check.copyright_year and check.copyright_year <= this_year - 3:
        problems.append(Problem(f"© {check.copyright_year} — сайт давно не обновляли", "Обновление сайта"))
    if not {"telegram", "whatsapp", "max"} & set(check.messengers):
        problems.append(Problem("нет ссылок на мессенджеры", "Telegram-бот для заявок", major=False))
    if not check.title or not check.description:
        problems.append(Problem("нет title или description для поиска", "SEO-основа", major=False))
    if not check.analytics:
        problems.append(Problem("не подключена аналитика", "Подключение аналитики", major=False))
    if not check.robots_txt:
        problems.append(Problem("нет robots.txt", "SEO-основа", major=False))
    return problems


def _is_high_value(texts: list[str], cfg: ScoringConfig) -> bool:
    joined = " ".join(texts).lower().replace("ё", "е")
    return any(stem.replace("ё", "е") in joined for stem in cfg.high_value_industries)


def _dedupe(items: list[str], limit: int) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        key = item.strip().lower().rstrip(".")
        if key and key not in seen:
            seen.add(key)
            result.append(item.strip().rstrip("."))
        if len(result) >= limit:
            break
    return result


def score_lead(
    check: SiteCheck,
    obs: SiteObservations,
    cfg: ScoringConfig,
    *,
    category: str = "",
    this_year: int,
    catalog_phones: list[str] | None = None,
    catalog_emails: list[str] | None = None,
    catalog_links: dict[str, str] | None = None,
) -> ScoreResult:
    site = site_score(check, cfg, obs.booking_relevant)
    mobile = mobile_score(check, cfg)
    tech = technical_problems(check, obs.booking_relevant, this_year)
    major = [p for p in tech if p.major]

    shares: dict[str, tuple[float, str]] = {}

    # 1. Насколько сайту нужна доработка: чем хуже сайт и мобильная версия, тем больше
    quality = 0.6 * site + 0.4 * mobile
    share = _clamp((90 - quality) / 70)
    if obs.site_outdated:
        share = _clamp(share + 0.15)
    shares["website_improvement"] = (
        share,
        f"сайт {site}/100, мобильная версия {mobile}/100" + (", сайт выглядит заброшенным" if obs.site_outdated else ""),
    )

    # 2. Что можно отдать Telegram-боту
    booking_share = {
        "phone_only": 0.35,
        "none": 0.35,
        "form": 0.25,
        "unknown": 0.2,
        "messenger": 0.15,
        "online": 0.05,
    }[obs.booking_method]
    share = booking_share
    reasons = [f"запись/заказ: {BOOKING_TITLES[obs.booking_method]}"]
    if not check.telegram_bot:
        share += 0.2
        reasons.append("своего Telegram-бота нет")
    if obs.repetitive_requests:
        share += 0.25
        reasons.append("много типовых обращений")
    if obs.automation_ideas:
        share += 0.1 * min(len(obs.automation_ideas), 2)
        reasons.append(f"идей для бота: {len(obs.automation_ideas)}")
    shares["telegram_automation"] = (_clamp(share), ", ".join(reasons))

    # 3. Платёжеспособность
    share = {"high": 0.55, "medium": 0.35, "low": 0.1}[obs.commercial_potential]
    share += {"large": 0.25, "medium": 0.25, "small": 0.1, "unknown": 0.1}[obs.business_scale]
    reasons = [
        f"потенциал по оценке Claude: {LEVEL_TITLES[obs.commercial_potential]}",
        f"масштаб: {SCALE_TITLES[obs.business_scale]}",
    ]
    if _is_high_value([category, obs.industry], cfg):
        share += 0.2
        reasons.append("сфера с высоким чеком")
    shares["commercial"] = (_clamp(share), ", ".join(reasons))

    # 4. Конкретные проблемы: технические (код) + по содержанию (Claude)
    found = len(major) + min(len(obs.problems), 3)
    shares["identified_need"] = (_clamp(found / 4), f"найдено проблем: {found}")

    # 5. Как связаться: телефон, почта, мессенджер, имя руководителя
    phones = check.phones or catalog_phones
    emails = check.emails or catalog_emails
    messengers = set(check.messengers) | set(catalog_links or {})
    share = (0.4 if phones else 0) + (0.3 if emails else 0)
    share += 0.2 if messengers & {"telegram", "whatsapp", "max", "vk", "vkontakte"} else 0
    share += 0.1 if obs.contact_person else 0
    reasons = [
        name
        for name, present in (
            ("телефон", phones),
            ("почта", emails),
            ("мессенджер", messengers),
            ("имя руководителя", obs.contact_person),
        )
        if present
    ]
    shares["contact"] = (_clamp(share), ", ".join(reasons) or "контактов не нашлось")

    # 6. Можно ли верить данным
    text_len = len(check.text)
    share = 0.3 if check.ok else 0.0
    share += 0.3 if text_len >= 1500 else 0.15 if text_len >= 400 else 0.0
    share += {"high": 0.4, "medium": 0.25, "low": 0.1}[obs.confidence]
    shares["data_confidence"] = (
        _clamp(share),
        f"текста на сайте: {text_len} символов, уверенность Claude: {CONFIDENCE_TITLES[obs.confidence]}",
    )

    breakdown: dict[str, dict[str, Any]] = {}
    total = 0.0
    for key, max_points in cfg.max_points.items():
        share, reason = shares[key]
        points = round(max_points * share, 1)
        total += points
        breakdown[key] = {"points": points, "max": max_points, "reason": reason}
    total_int = round(total)
    tier = "hot" if total_int >= cfg.hot else "warm" if total_int >= cfg.warm else "cold"

    problems = _dedupe([p.text for p in major] + obs.problems + [p.text for p in tech if not p.major], 8)
    offers = _dedupe([p.offer for p in major] + obs.offers, 4)
    return ScoreResult(
        site_score=site,
        mobile_score=mobile,
        total=total_int,
        tier=tier,
        breakdown=breakdown,
        problems=problems,
        offers=offers,
    )


BOOKING_TITLES = {
    "online": "онлайн",
    "form": "через форму",
    "messenger": "через мессенджер",
    "phone_only": "только по телефону",
    "none": "не предусмотрена",
    "unknown": "непонятно как",
}
LEVEL_TITLES = {"low": "низкий", "medium": "средний", "high": "высокий"}
CONFIDENCE_TITLES = {"low": "низкая", "medium": "средняя", "high": "высокая"}
SCALE_TITLES = {"small": "небольшой", "medium": "средний", "large": "крупный", "unknown": "неизвестен"}

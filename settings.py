"""Настройки бота: файлы config/settings.yaml и config/scoring.yaml.

Секреты (токены и ключи API) лежат не здесь, а в переменных окружения (.env).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent / "config"


def config_dir() -> Path:
    """Папка с settings.yaml и scoring.yaml. Читается при загрузке, чтобы работал CONFIG_DIR из .env."""
    return Path(os.getenv("CONFIG_DIR") or DEFAULT_CONFIG_DIR)


KNOWN_SOURCES = ("2gis", "yandex", "osm")

DEFAULT_CATEGORIES = [
    "Стоматология",
    "Автосервис",
    "Салон красоты",
    "Фитнес-клуб",
    "Кафе",
    "Медцентр",
    "Автомойка",
    "Юристы",
    "Магазин",
    "Гостиница",
    "Недвижимость",
    "Обучение",
    # Мастера: у многих вместо сайта Instagram, VK или Telegram и запись «в директ»
    "Маникюр",
    "Наращивание ресниц",
    "Брови",
    "Парикмахер",
    "Барбершоп",
    "Косметолог",
    "Массаж",
    "Визажист",
    "Тату",
]


@dataclass
class Settings:
    city: str = ""
    categories: list[str] = field(default_factory=lambda: list(DEFAULT_CATEGORIES))
    sources: list[str] = field(default_factory=lambda: list(KNOWN_SOURCES))
    companies_per_category: int = 10
    max_sites_per_run: int = 40
    search_interval_hours: float = 24
    notify_min_score: int = 75
    parallel_checks: int = 4
    check_socials: bool = True
    max_socials_per_run: int = 40
    about_me: str = ""


@dataclass
class ScoringConfig:
    max_points: dict[str, float]
    hot: int
    warm: int
    site_checks: dict[str, float]
    mobile_checks: dict[str, float]
    high_value_industries: list[str]


CRITERIA = (
    "website_improvement",
    "telegram_automation",
    "commercial",
    "identified_need",
    "contact",
    "data_confidence",
)
SITE_CHECKS = (
    "https",
    "mobile",
    "forms",
    "cta",
    "contacts",
    "online_booking",
    "messengers",
    "speed",
    "seo",
    "robots_txt",
    "analytics",
)
MOBILE_CHECKS = ("viewport", "responsive_css", "tel_links", "speed", "light_page")


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        log.warning("Нет файла %s, беру настройки по умолчанию", path)
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: ожидался словарь настроек, а там {type(data).__name__}")
    return data


def clean_list(value: Any) -> list[str]:
    """Список строк из YAML или из текста «a, b, c» без пустых и повторов."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.replace("\n", ",").split(",")
    result: list[str] = []
    for item in value:
        text = " ".join(str(item).split())
        if text and text.lower() not in {r.lower() for r in result}:
            result.append(text)
    return result


def load_settings(path: Path | None = None) -> Settings:
    data = _read_yaml(path or config_dir() / "settings.yaml")
    settings = Settings()
    known = {f.name for f in fields(Settings)}
    for key, value in data.items():
        if key not in known:
            log.warning("settings.yaml: неизвестная настройка %r, пропускаю", key)
            continue
        if value is None:
            continue
        default = getattr(settings, key)
        if isinstance(default, list):
            value = clean_list(value)
        elif isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int):
            value = int(value)
        elif isinstance(default, float):
            value = float(value)
        else:
            value = str(value).strip()
        setattr(settings, key, value)

    unknown = [s for s in settings.sources if s.lower() not in KNOWN_SOURCES]
    if unknown:
        log.warning("settings.yaml: неизвестные источники %s (есть: %s)", unknown, ", ".join(KNOWN_SOURCES))
    settings.sources = [s.lower() for s in settings.sources if s.lower() in KNOWN_SOURCES]
    settings.companies_per_category = max(1, settings.companies_per_category)
    settings.max_sites_per_run = max(1, settings.max_sites_per_run)
    settings.parallel_checks = max(1, settings.parallel_checks)
    settings.max_socials_per_run = max(0, settings.max_socials_per_run)
    return settings


def _numbers(section: Any, keys: tuple[str, ...], name: str) -> dict[str, float]:
    section = section or {}
    if not isinstance(section, dict):
        raise SystemExit(f"scoring.yaml: раздел {name} должен быть словарём")
    result = {}
    for key in keys:
        try:
            result[key] = float(section.get(key, 0) or 0)
        except (TypeError, ValueError):
            raise SystemExit(f"scoring.yaml: {name}.{key} должно быть числом") from None
    extra = set(section) - set(keys)
    if extra:
        log.warning("scoring.yaml: в %s неизвестные ключи %s, они не учитываются", name, sorted(extra))
    total = sum(result.values())
    if abs(total - 100) > 0.01:
        log.warning("scoring.yaml: сумма %s = %s, а не 100 — баллы будут в другой шкале", name, total)
    return result


def load_scoring(path: Path | None = None) -> ScoringConfig:
    data = _read_yaml(path or config_dir() / "scoring.yaml")
    thresholds = data.get("thresholds") or {}
    return ScoringConfig(
        max_points=_numbers(data.get("max_points"), CRITERIA, "max_points"),
        hot=int(thresholds.get("hot", 75)),
        warm=int(thresholds.get("warm", 50)),
        site_checks=_numbers(data.get("site_checks"), SITE_CHECKS, "site_checks"),
        mobile_checks=_numbers(data.get("mobile_checks"), MOBILE_CHECKS, "mobile_checks"),
        high_value_industries=[s.lower() for s in clean_list(data.get("high_value_industries"))],
    )

"""Мастера и компании без сайта: бот читает шапку их профиля в Instagram, VK или Telegram.

Бот не входит в аккаунты и никому не пишет. Он открывает публичную страницу профиля, как
обычный посетитель, и ищет в описании, как к мастеру записываются: «пишите в директ»,
«запись в лс», WhatsApp, «свободные окошки», ссылка на онлайн-запись.

Instagram часто не показывает профиль без входа, особенно серверам. Тогда бот так и пишет,
а мастера оценивает по данным справочника — шапку можно открыть самому по ссылке.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from site_check import PHONE_RE, FetchError, SiteFetcher

log = logging.getLogger(__name__)

NETWORK_TITLES = {"instagram": "Instagram", "vk": "VK", "telegram": "Telegram"}
# В таком порядке бот пробует профили компании: первый прочитанный и оценивает
NETWORK_ORDER = ("instagram", "vk", "telegram")

_INSTAGRAM_HOSTS = ("instagram.com", "instagr.am")
_VK_HOSTS = ("vk.com", "vk.ru", "vkontakte.ru")
_TELEGRAM_HOSTS = ("t.me", "telegram.me", "telegram.dog")

# Пути, которые не являются профилями
_INSTAGRAM_RESERVED = {
    "p", "reel", "reels", "tv", "stories", "explore", "accounts", "direct", "about", "developer",
    "legal", "privacy", "web", "challenge", "s", "share", "tags", "locations",
}  # fmt: skip
_VK_RESERVED = {
    "away.php", "feed", "im", "login", "share.php", "wall", "video", "photo", "audio", "app", "apps",
    "search", "groups", "friends", "settings", "write", "clips", "market", "docs", "albums",
}  # fmt: skip
_TELEGRAM_RESERVED = {"joinchat", "addstickers", "addemoji", "share", "proxy", "socks", "c", "iv", "setlanguage"}

_INSTAGRAM_NAME = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_VK_NAME = re.compile(r"^[A-Za-z0-9._]{2,64}$")
_TELEGRAM_NAME = re.compile(r"^[A-Za-z0-9_]{4,64}$")

# Веб-клиент Instagram передаёт этот номер приложения; без него API профиля не отвечает
INSTAGRAM_APP_ID = "936619743392459"


def _host_in(host: str, hosts: tuple[str, ...]) -> bool:
    host = host.lower().removeprefix("www.").removeprefix("m.")
    return any(host == h or host.endswith("." + h) for h in hosts)


def parse_social_url(url: str) -> tuple[str, str] | None:
    """Ссылка на профиль → (соцсеть, имя). Для постов, ссылок-приглашений и т. п. — None."""
    text = (url or "").strip()
    if not text:
        return None
    if not re.match(r"^https?://", text, re.I):
        text = "https://" + text.lstrip("/")
    parts = urlsplit(text)
    host = (parts.hostname or "").lower()
    segments = [s for s in parts.path.split("/") if s]
    if not segments:
        return None
    first = segments[0]
    if _host_in(host, _INSTAGRAM_HOSTS):
        name = first.lstrip("@")
        if name.lower() in _INSTAGRAM_RESERVED or not _INSTAGRAM_NAME.match(name):
            return None
        return "instagram", name.lower()
    if _host_in(host, _VK_HOSTS):
        if first.lower() in _VK_RESERVED or not _VK_NAME.match(first):
            return None
        return "vk", first.lower()
    if _host_in(host, _TELEGRAM_HOSTS):
        if first == "s" and len(segments) > 1:  # t.me/s/канал — лента канала
            first = segments[1]
        name = first.lstrip("@")
        if name.lower() in _TELEGRAM_RESERVED or name.startswith("+") or not _TELEGRAM_NAME.match(name):
            return None
        return "telegram", name.lower()
    return None


def profile_url(network: str, username: str) -> str:
    return {
        "instagram": f"https://www.instagram.com/{username}/",
        "vk": f"https://vk.com/{username}",
        "telegram": f"https://t.me/{username}",
    }[network]


def profile_key(network: str, username: str) -> str:
    """По этому ключу бот помнит, что профиль уже проверял (как домен для сайтов)."""
    host = {"instagram": "instagram.com", "vk": "vk.com", "telegram": "t.me"}[network]
    return f"{host}/{username.lower()}"


# Как в справочниках называются ссылки на соцсети
_LINK_NETWORKS = {"instagram": "instagram", "vkontakte": "vk", "vk": "vk", "telegram": "telegram"}


def _as_profile_url(network: str, value: str) -> str:
    value = value.strip()
    if "/" in value or "." in value.split("?")[0].lstrip("@"):
        return value
    return profile_url(network, value.lstrip("@"))  # в OSM часто пишут просто имя: «lak_nails»


def social_links(website: str, links: dict[str, str]) -> list[str]:
    """Профили компании в соцсетях из справочника, по порядку NETWORK_ORDER, без повторов."""
    found: dict[str, list[str]] = {network: [] for network in NETWORK_ORDER}
    candidates = [website] + [
        _as_profile_url(_LINK_NETWORKS[kind], value) for kind, value in links.items() if kind in _LINK_NETWORKS
    ]
    seen: set[str] = set()
    for candidate in candidates:
        parsed = parse_social_url(candidate) if candidate else None
        if not parsed:
            continue
        key = profile_key(*parsed)
        if key not in seen:
            seen.add(key)
            found[parsed[0]].append(profile_url(*parsed))
    return [url for network in NETWORK_ORDER for url in found[network]]


# ---------------------------------------------------------------- как записываются

CHANNEL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "online",
        re.compile(
            r"онлайн[\s-]*запис|запис\w*\s+(?:онлайн|по\s+ссылк|через\s+ссылк)|ссылк\w*\s+(?:для|на)\s+запис"
        ),
    ),
    ("direct", re.compile(r"директ(?!ор)|direct(?!or)|\bdm\b")),
    ("messages", re.compile(r"\bлс\b|\bл/с\b|\bл\.\s?с\b|личк|личн\w*\s+сообщ")),
    ("whatsapp", re.compile(r"whats\s?app|\bwa\b|ват[сц]?\s?ап|вотс?\s?ап|вацап")),
    ("telegram", re.compile(r"телеграм|telegram|\btg\b|\bтг\b")),
    ("phone", re.compile(r"по\s+телефону|звоните|позвоните|\+7[\s(-]*\d{3}|\b8[\s(-]*9\d\d")),
)
WRITE_RE = re.compile(r"\bпиши(?:те)?\b|\bнапиши(?:те)?\b")  # «пишите 👇» без канала — в личку профиля
SLOTS_RE = re.compile(r"окошк|свободн\w*\s+(?:окн|дат|врем|мест)")
BOOKING_HOSTS = (
    "yclients", "dikidi", "sonline", "booksy", "fresha", "altegio", "easyweek", "rubitime",
    "arnica", "onlinezapis", "bookon", "zapis.online", "beautybox",
)  # fmt: skip
LINK_PAGE_HOSTS = ("taplink", "linktr.ee", "hipolink", "mssg.me", "mepage", "lnk.bio")
METHOD_ORDER = ("online", "direct", "messages", "whatsapp", "telegram", "phone")


@dataclass
class Booking:
    method: str = "unknown"  # online / direct / messages / whatsapp / telegram / phone / unknown
    channels: list[str] = field(default_factory=list)
    slots: bool = False  # «свободные окошки» — расписание мастер ведёт вручную
    link_page: bool = False  # Taplink и подобные страницы-визитки

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Booking:
        data = data or {}
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


def detect_booking(text: str, links: list[str] | tuple[str, ...] = ()) -> Booking:
    normalized = (text or "").lower().replace("ё", "е")
    channels = [name for name, pattern in CHANNEL_PATTERNS if pattern.search(normalized)]
    lowered_links = [link.lower() for link in links]
    for link in lowered_links:
        if any(host in link for host in BOOKING_HOSTS) and "online" not in channels:
            channels.append("online")
        if ("wa.me" in link or "whatsapp" in link) and "whatsapp" not in channels:
            channels.append("whatsapp")
    if not channels and WRITE_RE.search(normalized):
        channels.append("messages")
    method = next((m for m in METHOD_ORDER if m in channels), "unknown")
    return Booking(
        method=method,
        channels=[m for m in METHOD_ORDER if m in channels],
        slots=bool(SLOTS_RE.search(normalized)),
        link_page=any(host in link for link in lowered_links for host in LINK_PAGE_HOSTS),
    )


# ---------------------------------------------------------------- профиль


@dataclass
class SocialProfile:
    network: str
    username: str
    url: str
    ok: bool = False  # шапку удалось прочитать
    error: str = ""
    name: str = ""
    bio: str = ""
    followers: int | None = None
    category: str = ""  # для бизнес-аккаунтов Instagram: «Nail Salon» и т. п.
    is_business: bool = False
    links: list[str] = field(default_factory=list)  # ссылки из шапки
    phone: str = ""

    @property
    def key(self) -> str:
        return profile_key(self.network, self.username)

    @property
    def title(self) -> str:
        return NETWORK_TITLES.get(self.network, self.network)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SocialProfile | None:
        if not data:
            return None
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


_MULTIPLIERS = {"k": 1_000, "к": 1_000, "тыс": 1_000, "m": 1_000_000, "м": 1_000_000, "млн": 1_000_000}
_COUNT_RE = re.compile(
    r"(\d[\d\s\u00a0\u202f.,]*)\s*(k|к|тыс\.?|m|м|млн)?\s*(?:followers|subscribers|members|подписчик|участник)",
    re.I,
)


def parse_count(text: str) -> int | None:
    """«1,234 Followers», «12,5 тыс. подписчиков», «3 456 subscribers» → число."""
    match = _COUNT_RE.search(text or "")
    if not match:
        return None
    number = re.sub(r"[\s\u00a0\u202f]", "", match.group(1)).rstrip(".,")
    suffix = (match.group(2) or "").lower().rstrip(".")
    if suffix:
        try:
            return round(float(number.replace(",", ".")) * _MULTIPLIERS[suffix])
        except ValueError:
            return None
    digits = re.sub(r"[.,]", "", number)
    return int(digits) if digits.isdigit() else None


def bio_phone(text: str) -> str:
    """Первый российский номер из шапки профиля: «8 (999) 000-11-22» → «+79990001122»."""
    match = PHONE_RE.search(text or "")
    if not match:
        return ""
    digits = re.sub(r"\D", "", match.group(0))
    return "+7" + digits[-10:]


def _meta(soup: BeautifulSoup, *names: str) -> str:
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            return " ".join(str(tag["content"]).split())
    return ""


def _quoted_bio(description: str) -> str:
    """Из «… (@user) on Instagram: "Запись в директ"» достаёт текст в кавычках."""
    for opener, closer in (('"', '"'), ("«", "»"), ("“", "”")):
        start = description.find(": " + opener)
        if start != -1:
            end = description.rfind(closer)
            if end > start + 3:
                return description[start + 3 : end].strip()
    return ""


class SocialReader:
    """Читает публичные профили. Instagram — по одному запросу с паузой, чтобы его не дёргать."""

    def __init__(
        self,
        fetcher: SiteFetcher,
        *,
        instagram: str = "https://www.instagram.com",
        vk: str = "https://vk.com",
        telegram: str = "https://t.me",
        instagram_pause: float = 3.0,
        instagram_cooldown: float = 1800,
    ):
        self.fetcher = fetcher
        self.bases = {"instagram": instagram.rstrip("/"), "vk": vk.rstrip("/"), "telegram": telegram.rstrip("/")}
        self.instagram_pause = instagram_pause
        self.instagram_cooldown = instagram_cooldown
        self._instagram_lock = asyncio.Lock()
        self._instagram_blocked_until = 0.0

    @property
    def instagram_blocked(self) -> bool:
        return time.monotonic() < self._instagram_blocked_until

    async def read(self, url: str) -> SocialProfile:
        parsed = parse_social_url(url)
        if not parsed:
            return SocialProfile(network="", username="", url=url, error="это не профиль Instagram, VK или Telegram")
        network, username = parsed
        profile = SocialProfile(network=network, username=username, url=profile_url(network, username))
        try:
            if network == "instagram":
                await self._instagram(profile)
            elif network == "vk":
                await self._vk(profile)
            else:
                await self._telegram(profile)
        except FetchError as e:
            profile.error = f"{profile.title} не открылся: {e}"
        except Exception as e:  # чужая страница не должна ронять поиск
            log.exception("Не получилось прочитать профиль %s", profile.url)
            profile.error = f"{profile.title}: не получилось разобрать страницу ({e.__class__.__name__})"
        if profile.ok and not profile.phone:
            profile.phone = bio_phone(profile.bio)
        return profile

    # ---- Instagram

    async def _instagram(self, profile: SocialProfile) -> None:
        if self.instagram_blocked:
            profile.error = "Instagram не показывает профили без входа в аккаунт (пробую снова позже)"
            return
        async with self._instagram_lock:
            try:
                if await self._instagram_api(profile) is None:
                    await self._instagram_page(profile)
            finally:
                if self.instagram_pause:
                    await asyncio.sleep(self.instagram_pause)
        if not profile.ok and "без входа" in profile.error:
            self._instagram_blocked_until = time.monotonic() + self.instagram_cooldown
            log.warning("Instagram не пускает без входа, пауза %.0f мин", self.instagram_cooldown / 60)

    async def _instagram_api(self, profile: SocialProfile) -> bool | None:
        """JSON-API веб-версии. True/False — ответ получен; None — пробуем обычную страницу."""
        page = await self.fetcher.fetch(
            f"{self.bases['instagram']}/api/v1/users/web_profile_info/?username={profile.username}",
            max_bytes=2_000_000,
            headers={"X-IG-App-ID": INSTAGRAM_APP_ID, "Accept": "application/json"},
        )
        if page.status == 404:
            profile.error = "профиль Instagram не найден"
            return False
        if page.status != 200 or "/accounts/login" in page.url:
            return None
        try:
            data = json.loads(page.body.decode("utf-8", "replace"))
        except ValueError:
            return None
        user = (data.get("data") or {}).get("user") if isinstance(data, dict) else None
        if not isinstance(user, dict):
            if isinstance(data, dict) and data.get("status") == "ok":
                profile.error = "профиль Instagram не найден"
                return False
            return None
        profile.ok = True
        profile.name = " ".join(str(user.get("full_name") or "").split())
        profile.bio = str(user.get("biography") or "").strip()
        followers = (user.get("edge_followed_by") or {}).get("count")
        profile.followers = int(followers) if isinstance(followers, int) else None
        profile.category = str(user.get("category_name") or user.get("business_category_name") or "")
        profile.is_business = bool(user.get("is_business_account") or user.get("is_professional_account"))
        links = [str(link.get("url")) for link in user.get("bio_links") or [] if isinstance(link, dict) and link.get("url")]
        if user.get("external_url"):
            links.insert(0, str(user["external_url"]))
        profile.links = list(dict.fromkeys(links))
        profile.phone = str(user.get("business_phone_number") or "")
        return True

    async def _instagram_page(self, profile: SocialProfile) -> None:
        page = await self.fetcher.fetch(f"{self.bases['instagram']}/{profile.username}/", max_bytes=2_000_000)
        if "/accounts/login" in page.url or "/challenge" in page.url or page.status in (401, 403, 429):
            profile.error = "Instagram не показывает профиль без входа в аккаунт"
            return
        if page.status == 404:
            profile.error = "профиль Instagram не найден"
            return
        soup = BeautifulSoup(page.html, "lxml")
        description = _meta(soup, "description", "og:description")
        # Без входа Instagram отдаёт общую страницу «Войдите или зарегистрируйтесь» — в ней нет @имени
        if f"@{profile.username}" not in description.lower():
            profile.error = "Instagram не показывает профиль без входа в аккаунт"
            return
        profile.ok = True
        profile.bio = _quoted_bio(description)
        profile.followers = parse_count(description)
        title = _meta(soup, "og:title")
        profile.name = re.sub(r"\s*\(@[^)]*\).*$", "", title).strip()

    # ---- VK

    async def _vk(self, profile: SocialProfile) -> None:
        page = await self.fetcher.fetch(f"{self.bases['vk']}/{profile.username}", max_bytes=3_000_000)
        path = urlsplit(page.url).path
        if path.startswith(("/login", "/429", "/blank", "/challenge")) or page.status in (401, 403, 429):
            profile.error = "VK не показывает страницу без входа"
            return
        if page.status == 404:
            profile.error = "страница VK не найдена"
            return
        soup = BeautifulSoup(page.html, "lxml")
        title = _meta(soup, "og:title") or (soup.title.get_text(" ", strip=True) if soup.title else "")
        description = _meta(soup, "og:description", "description")
        if not title or title.lower() in ("вконтакте", "vk", "ошибка"):
            profile.error = "страница VK не найдена или закрыта"
            return
        profile.ok = True
        profile.name = re.sub(r"\s*\|\s*(ВКонтакте|VK)\s*$", "", title).strip()
        profile.bio = description
        profile.followers = parse_count(soup.get_text(" ", strip=True))
        profile.is_business = bool(re.match(r"^(club|public|event)\d+$", profile.username)) or "подписчик" in soup.get_text()

    # ---- Telegram

    async def _telegram(self, profile: SocialProfile) -> None:
        page = await self.fetcher.fetch(f"{self.bases['telegram']}/{profile.username}", max_bytes=1_000_000)
        if page.status >= 400:
            profile.error = f"Telegram ответил ошибкой {page.status}"
            return
        soup = BeautifulSoup(page.html, "lxml")
        title = soup.select_one(".tgme_page_title")
        if title is None:
            profile.error = "профиль Telegram не найден"
            return
        profile.ok = True
        profile.name = title.get_text(" ", strip=True)
        description = soup.select_one(".tgme_page_description")
        profile.bio = description.get_text("\n", strip=True) if description else ""
        extra = soup.select_one(".tgme_page_extra")
        extra_text = extra.get_text(" ", strip=True) if extra else ""
        profile.followers = parse_count(extra_text)
        profile.is_business = profile.followers is not None  # у каналов и групп есть подписчики
        profile.links = [a["href"] for a in description.select("a[href]")] if description else []

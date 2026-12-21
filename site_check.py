"""Открывает сайт компании и проверяет, что на нём есть.

Проверки: HTTPS, мобильная версия (meta viewport), формы заявок, призывы к действию,
контакты, онлайн-запись, мессенджеры, скорость, title/description, robots.txt, аналитика.
Текст страниц потом разбирает Claude или, если ключа нет, rules.py, а баллы считает scoring.py.
"""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import logging
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
}
MAX_REDIRECTS = 8
PAGE_LIMIT = 3_000_000  # больше 3 МБ HTML не читаем
CSS_LIMIT = 800_000
MAIN_TEXT_LIMIT = 9000  # сколько символов текста главной отдавать на разбор
EXTRA_TEXT_LIMIT = 3000  # и сколько — с каждой дополнительной страницы
MIN_TEXT = 80  # меньше — это заглушка или сайт, который рисуется только JavaScript'ом

CTA_WORDS = (
    "записаться",
    "запишитесь",
    "записать",
    "запись на",
    "онлайн-запись",
    "онлайн запись",
    "заявк",
    "заказать",
    "закажите",
    "оформить заказ",
    "купить",
    "в корзину",
    "консультац",
    "рассчитать",
    "расчет стоимост",
    "узнать цен",
    "узнать стоимост",
    "перезвон",
    "обратный звонок",
    "позвоните мне",
    "забронировать",
    "бронирован",
    "подобрать",
    "оставьте контакт",
    "оставить контакт",
    "связаться с нами",
    "написать нам",
    "задать вопрос",
    "вызвать мастер",
    "вызов мастер",
    "получить скидк",
    "получить предложен",
    "получить расчет",
    "получить прайс",
)

# Сторонние виджеты, которые собирают заявки (квизы, формы CRM, обратный звонок)
FORM_WIDGETS = {
    "marquiz": "Marquiz",
    "b24-form": "форма Битрикс24",
    "bitrix24.ru/b24": "форма Битрикс24",
    "amoforms": "форма amoCRM",
    "forms.amocrm": "форма amoCRM",
    "envybox": "Envybox",
    "callbackhunter": "CallbackHunter",
    "callbackkiller": "CallbackKILLER",
    "leadback": "LeadBack",
}

BOOKING_WIDGETS = {
    "yclients": "YCLIENTS",
    "dikidi": "DIKIDI",
    "sonline": "Sonline",
    "arnica.pro": "Arnica",
    "medods": "MedODS",
    "infoclinica": "Инфоклиника",
    "medflex": "MedFlex",
    "medesk": "Medesk",
    "bnovo": "Bnovo",
    "travelline": "TravelLine",
    "otelms": "OTELMS",
    "restoplace": "Restoplace",
    "guestme": "GuestMe",
    "leclick": "LeClick",
    "remarked": "ReMarked",
    "simplybook": "SimplyBook",
    "fitbase": "Fitbase",
    "mobifitness": "Mobifitness",
    "easyweek": "EasyWeek",
    "booksy": "Booksy",
    "rnova": "RNOVA",
}
BOOKING_PHRASES = (
    "онлайн-запись",
    "онлайн запись",
    "записаться онлайн",
    "запись онлайн",
    "онлайн-бронирование",
    "онлайн бронирование",
    "забронировать онлайн",
    "бронирование онлайн",
    "забронировать столик",
    "забронировать номер",
)

CHAT_WIDGETS = {
    "jivosite": "JivoSite",
    "code.jivo": "JivoSite",
    "jivo.ru": "JivoSite",
    "talk-me": "Talk-Me",
    "carrotquest": "Carrot quest",
    "chatra": "Chatra",
    "livetex": "LiveTex",
    "verbox": "Verbox",
    "redhelper": "RedHelper",
    "webim": "Webim",
    "usedesk": "UseDesk",
    "wazzup": "Wazzup",
    "crm/site_button": "онлайн-чат Битрикс24",
    "openlines": "онлайн-чат Битрикс24",
}

ANALYTICS = {
    "mc.yandex.ru": "Яндекс Метрика",
    "metrika": "Яндекс Метрика",
    "ym(": "Яндекс Метрика",
    "googletagmanager.com": "Google Tag Manager",
    "google-analytics.com": "Google Analytics",
    "gtag(": "Google Analytics",
    "top-fwz1.mail.ru": "Top.Mail.Ru",
    "top.mail.ru": "Top.Mail.Ru",
    "vk.com/rtrg": "пиксель VK",
}

CMS_MARKERS = (
    ("tildacdn", "Tilda"),
    ("tilda.ws", "Tilda"),
    ("wixstatic", "Wix"),
    ("wp-content", "WordPress"),
    ("wp-includes", "WordPress"),
    ("/bitrix/", "1С-Битрикс"),
    ("nethouse", "Nethouse"),
    ("ukit", "uKit"),
    ("insales", "InSales"),
    ("flexbe", "Flexbe"),
    ("lpmotor", "LPmotor"),
    ("craftum", "Craftum"),
    ("taplink", "Taplink"),
    ("creatium", "Creatium"),
    ("shopify", "Shopify"),
    ("catalog/view/theme", "OpenCart"),
    ("/media/jui/", "Joomla"),
    ("joomla", "Joomla"),
    ("drupal", "Drupal"),
    ("modx", "MODX"),
    ("umi-cms", "UMI.CMS"),
    ("netcat", "NetCat"),
)

PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-\u00a0\u2010-\u2013]*\(?\d{3}\)?[\s\-\u00a0\u2010-\u2013]*"
    r"\d{3}[\s\-\u00a0\u2010-\u2013]*\d{2}[\s\-\u00a0\u2010-\u2013]*\d{2}(?!\d)"
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
NOT_EMAIL_ENDINGS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
YEAR = r"((?:19|20)\d{2})"
COPYRIGHT_RES = (
    re.compile(rf"(?:©|\(c\)|copyright)[^\d\n]{{0,60}}{YEAR}(?:\s*[-–—]\s*{YEAR})?", re.I),
    re.compile(rf"{YEAR}(?:\s*[-–—]\s*{YEAR})?\s*(?:©|\(c\))", re.I),
)
CONTACT_HINTS = ("contact", "kontakt", "контакт")
SERVICE_HINTS = ("uslug", "service", "price", "prajs", "prais", "ceny", "tseny", "услуг", "цены", "прайс", "стоимост")
SKIP_LINK_ENDINGS = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar")


class FetchError(Exception):
    """Страницу не удалось открыть."""


class PublicResolver(AbstractResolver):
    """Не пускает бота во внутреннюю сеть сервера (127.0.0.1, 10.0.0.0/8, 169.254.x.x…)."""

    def __init__(self) -> None:
        self._inner = aiohttp.DefaultResolver()

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        infos = await self._inner.resolve(host, port, family)
        public = [info for info in infos if ipaddress.ip_address(info["host"].split("%")[0]).is_global]
        if not public:
            raise OSError(f"{host} указывает во внутреннюю сеть")
        return public

    async def close(self) -> None:
        await self._inner.close()


def make_session(allow_private: bool = False) -> aiohttp.ClientSession:
    connector = aiohttp.TCPConnector(
        resolver=None if allow_private else PublicResolver(),
        limit=30,
        limit_per_host=4,
        ttl_dns_cache=300,
    )
    return aiohttp.ClientSession(connector=connector, headers=BROWSER_HEADERS)


@dataclass
class Page:
    url: str
    status: int
    content_type: str
    body: bytes
    seconds: float
    ssl_valid: bool
    redirects: list[str] = field(default_factory=list)

    @property
    def html(self) -> str:
        return decode_html(self.body, self.content_type)


def decode_html(body: bytes, content_type: str = "") -> str:
    charset = None
    match = re.search(r"charset=[\"']?([\w-]+)", content_type or "", re.I)
    if match:
        charset = match.group(1)
    else:
        head = body[:4096].decode("ascii", "ignore")
        match = re.search(r"<meta[^>]+charset=[\"']?([\w-]+)", head, re.I)
        if match:
            charset = match.group(1)
    for encoding in (charset, "utf-8", "cp1251"):
        if not encoding:
            continue
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


def _describe(error: Exception) -> str:
    if isinstance(error, aiohttp.ClientConnectorError):
        return "сайт не открывается (не удалось подключиться)"
    if isinstance(error, aiohttp.ServerDisconnectedError):
        return "сервер сайта оборвал соединение"
    if isinstance(error, aiohttp.InvalidURL):
        return "неправильная ссылка"
    return f"сайт не открылся ({error.__class__.__name__})"


class SiteFetcher:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        allow_private: bool = False,
        timeout: float = 20,
    ):
        self.session = session
        self.allow_private = allow_private
        self.timeout = aiohttp.ClientTimeout(total=timeout, connect=10)

    def _check_target(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise FetchError("неправильная ссылка")
        if self.allow_private:
            return
        try:
            ip = ipaddress.ip_address(parts.hostname)
        except ValueError:
            return  # доменное имя: внутренние адреса отсеет PublicResolver
        if not ip.is_global:
            raise FetchError("адрес во внутренней сети, такое не открываю")

    async def fetch(
        self, url: str, *, max_bytes: int = PAGE_LIMIT, headers: dict[str, str] | None = None
    ) -> Page:
        started = time.monotonic()
        verify = True
        redirects: list[str] = []
        current = url
        while True:
            self._check_target(current)
            try:
                async with self.session.get(
                    current, allow_redirects=False, ssl=verify, timeout=self.timeout, headers=headers
                ) as resp:
                    location = resp.headers.get("Location")
                    if resp.status in (301, 302, 303, 307, 308) and location:
                        if len(redirects) >= MAX_REDIRECTS:
                            raise FetchError("слишком много перенаправлений")
                        current = urljoin(current, location)
                        redirects.append(current)
                        continue
                    body = await _read_limited(resp, max_bytes)
                    return Page(
                        url=current,
                        status=resp.status,
                        content_type=resp.headers.get("Content-Type", ""),
                        body=body,
                        seconds=time.monotonic() - started,
                        ssl_valid=verify,
                        redirects=redirects,
                    )
            except aiohttp.ClientSSLError as e:
                if not verify:
                    raise FetchError("ошибка защищённого соединения (SSL)") from e
                verify = False  # смотрим сайт дальше, но запоминаем, что сертификат битый
            except TimeoutError as e:  # в том числе таймауты aiohttp
                raise FetchError(f"сайт не ответил за {self.timeout.total:.0f} с") from e
            except aiohttp.ClientError as e:
                raise FetchError(_describe(e)) from e


async def _read_limited(resp: aiohttp.ClientResponse, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.content.iter_chunked(64 * 1024):
        chunks.append(chunk)
        total += len(chunk)
        if total >= limit:
            break
    return b"".join(chunks)[:limit]


# ---------------------------------------------------------------- разбор HTML


@dataclass
class PageFacts:
    title: str = ""
    description: str = ""
    viewport: str = ""
    generator: str = ""
    forms: int = 0
    form_widgets: list[str] = field(default_factory=list)
    cta: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    tel_links: int = 0
    booking: list[str] = field(default_factory=list)
    messengers: dict[str, str] = field(default_factory=dict)
    telegram_bot: str = ""
    chat_widgets: list[str] = field(default_factory=list)
    analytics: list[str] = field(default_factory=list)
    cms: str = ""
    copyright_year: int | None = None
    text: str = ""
    contact_page: str = ""
    services_page: str = ""
    stylesheets: list[str] = field(default_factory=list)
    media_queries: bool = False


def _add(items: list[str], value: str, limit: int = 10) -> None:
    if value and value not in items and len(items) < limit:
        items.append(value)


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def _same_site(a: str, b: str) -> bool:
    host_a = (urlsplit(a).hostname or "").removeprefix("www.")
    host_b = (urlsplit(b).hostname or "").removeprefix("www.")
    return bool(host_a) and host_a == host_b


def _is_lead_form(form: Any) -> bool:
    if (form.get("role") or "").lower() == "search" or "search" in (form.get("action") or "").lower():
        return False
    fields_ = form.find_all(["input", "textarea", "select"])
    input_types = [(f.get("type") or "text").lower() for f in fields_ if f.name == "input"]
    if "password" in input_types or "search" in input_types:
        return False
    names = " ".join(
        f"{f.get('name') or ''} {f.get('placeholder') or ''}".lower() for f in fields_ if f.name != "select"
    )
    visible = [t for t in input_types if t not in ("hidden", "submit", "button", "checkbox", "radio")]
    if re.search(r"(^|\s)(q|s|search|query|поиск)(\s|$)", names) and len(visible) <= 1:
        return False
    return bool(form.find("textarea")) or any(t in ("tel", "email", "text", "number") for t in visible)


def copyright_year(text: str) -> int | None:
    this_year = datetime.date.today().year
    years = []
    for regex in COPYRIGHT_RES:
        for match in regex.finditer(text):
            years += [int(y) for y in match.groups() if y]
    years = [y for y in years if 1995 <= y <= this_year]
    return max(years) if years else None


def visible_text(soup: BeautifulSoup) -> str:
    for tag in soup(["script", "style", "noscript", "svg", "template", "iframe", "head"]):
        tag.decompose()
    lines: list[str] = []
    seen: set[str] = set()
    for line in soup.get_text("\n").splitlines():
        line = " ".join(line.split())
        if len(line) < 2 or line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return "\n".join(lines)


def analyze_html(html: str, base_url: str) -> PageFacts:
    facts = PageFacts()
    soup = BeautifulSoup(html, "lxml")
    raw = html.lower()

    if soup.title and soup.title.string:
        facts.title = " ".join(soup.title.string.split())[:200]
    for meta in soup.find_all("meta"):
        name = (meta.get("name") or meta.get("property") or "").lower()
        content = " ".join((meta.get("content") or "").split())
        if name == "description" and not facts.description:
            facts.description = content[:300]
        elif name == "viewport":
            facts.viewport = content
        elif name == "generator":
            facts.generator = content[:80]

    facts.forms = sum(1 for form in soup.find_all("form") if _is_lead_form(form))
    for marker, title in FORM_WIDGETS.items():
        if marker in raw:
            _add(facts.form_widgets, title)

    # Кнопки и ссылки с призывом к действию
    candidates = soup.find_all(["a", "button"]) + soup.find_all(attrs={"role": "button"})
    for tag in candidates:
        text = " ".join(tag.get_text(" ").split())
        if 2 < len(text) <= 60 and any(word in _norm(text) for word in CTA_WORDS):
            _add(facts.cta, text, 8)
    for tag in soup.find_all("input"):
        if (tag.get("type") or "").lower() in ("submit", "button"):
            value = " ".join((tag.get("value") or "").split())
            if value and any(word in _norm(value) for word in CTA_WORDS):
                _add(facts.cta, value, 8)

    contact_page = services_page = ""
    for link in soup.find_all("a", href=True):
        href = link["href"].strip()
        low = href.lower()
        if low.startswith("tel:"):
            facts.tel_links += 1
            _add(facts.phones, re.sub(r"[^\d+]", "", href[4:]), 5)
            continue
        if low.startswith("mailto:"):
            _add(facts.emails, href[7:].split("?")[0].strip(), 5)
            continue
        if "t.me/" in low or "telegram.me/" in low or low.startswith("tg://"):
            facts.messengers.setdefault("telegram", href)
            username = re.search(r"(?:t\.me/|telegram\.me/|domain=)@?([\w]+)", href, re.I)
            if username and username.group(1).lower().endswith("bot"):
                facts.telegram_bot = facts.telegram_bot or href
        elif any(m in low for m in ("wa.me/", "api.whatsapp.com", "whatsapp://", "chat.whatsapp.com")):
            facts.messengers.setdefault("whatsapp", href)
        elif low.startswith("viber://"):
            facts.messengers.setdefault("viber", href)
        elif re.search(r"//(m\.)?vk\.(com|ru)/(?!share)", low):
            facts.messengers.setdefault("vk", href)
        elif "max.ru/" in low:
            facts.messengers.setdefault("max", href)

        absolute = urljoin(base_url, href)
        if not absolute.startswith(("http://", "https://")) or not _same_site(absolute, base_url):
            continue
        path = urlsplit(absolute).path.lower()
        if path.endswith(SKIP_LINK_ENDINGS) or absolute.split("#")[0].rstrip("/") == base_url.split("#")[0].rstrip("/"):
            continue
        hint = f"{path} {_norm(link.get_text(' '))}"
        if not contact_page and any(h in hint for h in CONTACT_HINTS):
            contact_page = absolute.split("#")[0]
        elif not services_page and any(h in hint for h in SERVICE_HINTS):
            services_page = absolute.split("#")[0]
    facts.contact_page, facts.services_page = contact_page, services_page

    for marker, title in BOOKING_WIDGETS.items():
        if marker in raw:
            _add(facts.booking, title)
    for marker, title in CHAT_WIDGETS.items():
        if marker in raw:
            _add(facts.chat_widgets, title)
    for marker, title in ANALYTICS.items():
        if marker in raw:
            _add(facts.analytics, title)

    generator = facts.generator.lower()
    for marker, title in CMS_MARKERS:
        if marker in generator or marker in raw:
            facts.cms = title
            break
    if not facts.cms and facts.generator:
        facts.cms = facts.generator.split()[0]

    for link in soup.find_all("link", href=True):
        rel = " ".join(link.get("rel") or []).lower()
        if "stylesheet" not in rel:
            continue
        if re.search(r"(max|min)-width", link.get("media") or "", re.I):
            facts.media_queries = True
        _add(facts.stylesheets, urljoin(base_url, link["href"]), 20)
    for style in soup.find_all("style"):
        if has_media_queries(style.get_text()):
            facts.media_queries = True
            break

    text = visible_text(soup)
    facts.text = text
    norm_text = _norm(text)
    for phrase in BOOKING_PHRASES:
        if phrase in norm_text:
            _add(facts.booking, "онлайн-запись на сайте")
            break
    for match in PHONE_RE.finditer(text):
        _add(facts.phones, match.group(0).strip(), 5)
    for match in EMAIL_RE.finditer(text):
        email = match.group(0)
        if not email.lower().endswith(NOT_EMAIL_ENDINGS):
            _add(facts.emails, email, 5)
    facts.copyright_year = copyright_year(text)
    return facts


def has_media_queries(css: str) -> bool:
    return bool(re.search(r"@media[^{]*(max|min)-width", css, re.I))


# ---------------------------------------------------------------- проверка сайта


@dataclass
class SiteCheck:
    url: str
    final_url: str = ""
    ok: bool = False
    error: str = ""
    status: int = 0
    https: bool = False
    ssl_valid: bool = False
    seconds: float = 0.0
    html_bytes: int = 0
    title: str = ""
    description: str = ""
    viewport: str = ""
    responsive_css: bool = False
    forms: int = 0
    form_widgets: list[str] = field(default_factory=list)
    cta: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    tel_links: bool = False
    booking: list[str] = field(default_factory=list)
    messengers: dict[str, str] = field(default_factory=dict)
    telegram_bot: str = ""
    chat_widgets: list[str] = field(default_factory=list)
    analytics: list[str] = field(default_factory=list)
    cms: str = ""
    robots_txt: bool = False
    copyright_year: int | None = None
    text: str = ""
    text_cut: bool = False  # страницы длинные, в text попало только начало
    pages: list[str] = field(default_factory=list)

    @property
    def mobile_viewport(self) -> bool:
        return "width=device-width" in self.viewport.replace(" ", "").lower()

    @property
    def lead_capture(self) -> bool:
        """Есть ли на сайте способ оставить заявку: форма или виджет."""
        return self.forms > 0 or bool(self.form_widgets)

    def to_dict(self, with_text: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if not with_text:
            data["text"] = ""
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SiteCheck:
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})

    def summary_lines(self) -> list[str]:
        """Итог проверки по пунктам — его видит Claude вместе с текстом сайта."""

        def yes(flag: Any) -> str:
            return "есть" if flag else "нет"

        messengers = ", ".join(self.messengers) or "нет"
        return [
            f"HTTPS: {'да' if self.https else 'нет'}" + ("" if self.ssl_valid or not self.https else " (сертификат с ошибкой)"),
            f"meta viewport: {self.viewport or 'нет'}",
            f"адаптивные стили (@media): {yes(self.responsive_css)}",
            f"формы заявок: {self.forms}" + (f", виджеты: {', '.join(self.form_widgets)}" if self.form_widgets else ""),
            f"призывы к действию: {', '.join(self.cta) or 'нет'}",
            f"телефоны: {', '.join(self.phones) or 'нет'}; кликабельный телефон (tel:): {yes(self.tel_links)}",
            f"e-mail: {', '.join(self.emails) or 'нет'}",
            f"онлайн-запись: {', '.join(self.booking) or 'не найдена'}",
            f"мессенджеры: {messengers}; Telegram-бот: {yes(self.telegram_bot)}",
            f"онлайн-чат: {', '.join(self.chat_widgets) or 'нет'}",
            f"аналитика: {', '.join(self.analytics) or 'нет'}",
            f"CMS/конструктор: {self.cms or 'не определён'}",
            f"загрузка главной: {self.seconds:.1f} с, размер HTML: {self.html_bytes // 1024} КБ",
            f"robots.txt: {yes(self.robots_txt)}",
            f"год в копирайте: {self.copyright_year or 'не указан'}",
        ]


def _swap_scheme(url: str) -> str:
    parts = urlsplit(url)
    scheme = "https" if parts.scheme == "http" else "http"
    return urlunsplit((scheme, parts.netloc, parts.path, parts.query, parts.fragment))


# HTML разбирается по одной странице за раз. Параллельно это не быстрее (Python всё равно
# выполняет такой код по очереди), а памяти уходит в разы больше — и Railway берёт за неё деньги.
_PARSER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="html-parser")


async def parse_html(html: str, base_url: str) -> PageFacts:
    return await asyncio.get_running_loop().run_in_executor(_PARSER, analyze_html, html, base_url)


def _is_html(page: Page) -> bool:
    content_type = page.content_type.lower()
    if "html" in content_type:
        return True
    return not content_type and b"<html" in page.body[:5000].lower()


async def _fetch_text(fetcher: SiteFetcher, url: str) -> PageFacts | None:
    try:
        page = await fetcher.fetch(url, max_bytes=1_500_000)
    except FetchError as e:
        log.debug("Не открылась %s: %s", url, e)
        return None
    if page.status >= 400 or not _is_html(page):
        return None
    return await parse_html(page.html, page.url)


async def _fetch_robots(fetcher: SiteFetcher, site_url: str) -> bool:
    parts = urlsplit(site_url)
    try:
        page = await fetcher.fetch(f"{parts.scheme}://{parts.netloc}/robots.txt", max_bytes=200_000)
    except FetchError:
        return False
    if page.status != 200:
        return False
    return b"user-agent" in page.body.lower() and b"<html" not in page.body[:500].lower()


async def _fetch_css_media(fetcher: SiteFetcher, url: str) -> bool:
    try:
        page = await fetcher.fetch(url, max_bytes=CSS_LIMIT)
    except FetchError:
        return False
    if page.status >= 400:
        return False
    return has_media_queries(page.body.decode("utf-8", "ignore"))


async def check_site(url: str, fetcher: SiteFetcher) -> SiteCheck:
    check = SiteCheck(url=url)
    try:
        page = await fetcher.fetch(url)
    except FetchError as first_error:
        try:  # бывает, что сайт работает только по https (или только по http)
            page = await fetcher.fetch(_swap_scheme(url))
        except FetchError:
            check.error = str(first_error)
            return check

    check.final_url = page.url
    check.status = page.status
    check.seconds = max(round(page.seconds, 2), 0.01)  # 0.0 значит «не замеряли»
    check.html_bytes = len(page.body)
    check.https = page.url.startswith("https://")
    check.ssl_valid = check.https and page.ssl_valid
    if page.status >= 400:
        check.error = f"сайт отвечает ошибкой HTTP {page.status}"
        return check
    if not _is_html(page):
        check.error = "по ссылке не веб-страница"
        return check

    facts = await parse_html(page.html, page.url)
    extra_urls = list(dict.fromkeys(u for u in (facts.contact_page, facts.services_page) if u and u != page.url))
    css_urls = [] if facts.media_queries else facts.stylesheets[:2]
    robots, extras, css = await asyncio.gather(
        _fetch_robots(fetcher, page.url),
        asyncio.gather(*(_fetch_text(fetcher, u) for u in extra_urls)),
        asyncio.gather(*(_fetch_css_media(fetcher, u) for u in css_urls)),
    )

    check.robots_txt = robots
    check.title = facts.title
    check.description = facts.description
    check.viewport = facts.viewport
    check.responsive_css = facts.media_queries or any(css)
    check.cms = facts.cms
    check.copyright_year = facts.copyright_year
    check.pages = [page.url]

    texts = [f"[Главная страница: {page.url}]\n{facts.text[:MAIN_TEXT_LIMIT]}"]
    check.text_cut = len(facts.text) > MAIN_TEXT_LIMIT
    all_facts = [facts]
    for extra_url, extra in zip(extra_urls, extras, strict=True):
        if extra is None:
            continue
        all_facts.append(extra)
        check.pages.append(extra_url)
        texts.append(f"[Страница {extra_url}]\n{extra.text[:EXTRA_TEXT_LIMIT]}")
        check.text_cut = check.text_cut or len(extra.text) > EXTRA_TEXT_LIMIT
    check.text = "\n\n".join(texts)

    for item in all_facts:
        check.forms += item.forms
        check.tel_links = check.tel_links or item.tel_links > 0
        check.telegram_bot = check.telegram_bot or item.telegram_bot
        for key, value in item.messengers.items():
            check.messengers.setdefault(key, value)
        for name in ("form_widgets", "cta", "phones", "emails", "booking", "chat_widgets", "analytics"):
            target = getattr(check, name)
            for value in getattr(item, name):
                _add(target, value, 8)

    if len(facts.text) < MIN_TEXT:
        check.error = "на главной почти нет текста (заглушка или сайт, который показывается только через JavaScript)"
        return check
    check.ok = True
    return check

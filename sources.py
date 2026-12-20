"""Где бот берёт компании: 2ГИС, Яндекс (API поиска по организациям) и OpenStreetMap.

Каждый источник по городу и категории отдаёт компании по одной (async-генератор),
пока бот не наберёт сколько нужно новых сайтов.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

import aiohttp

log = logging.getLogger(__name__)

HTTP_TIMEOUT = aiohttp.ClientTimeout(total=40)

# Это не собственный сайт компании, а страница в соцсети, справочнике или сервисе записи
NOT_OWN_SITE = (
    "vk.com",
    "vk.ru",
    "vkontakte.ru",
    "ok.ru",
    "instagram.com",
    "facebook.com",
    "fb.com",
    "t.me",
    "telegram.me",
    "wa.me",
    "whatsapp.com",
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "2gis.ru",
    "2gis.com",
    "yandex.ru",
    "ya.ru",
    "google.com",
    "zoon.ru",
    "yell.ru",
    "flamp.ru",
    "avito.ru",
    "prodoctorov.ru",
    "napopravku.ru",
    "yclients.com",
    "dikidi.net",
    "dikidi.ru",
    "hh.ru",
    "ozon.ru",
    "wildberries.ru",
)


class SourceError(Exception):
    """Источник не ответил или отказал (например, неверный ключ API)."""


@dataclass
class Company:
    name: str
    website: str
    category: str
    city: str
    source: str
    address: str = ""
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)  # telegram, whatsapp, vk…
    rubrics: list[str] = field(default_factory=list)
    source_id: str = ""

    @property
    def domain(self) -> str:
        return site_domain(self.website)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "website": self.website,
            "category": self.category,
            "city": self.city,
            "source": self.source,
            "address": self.address,
            "phones": self.phones,
            "emails": self.emails,
            "links": self.links,
            "rubrics": self.rubrics,
            "source_id": self.source_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Company:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


_DOMAIN_RE = re.compile(r"^[\w.-]+\.[^\W\d_]{2,}(?::\d+)?(?:[/?#].*)?$", re.UNICODE)


def normalize_url(raw: str | None) -> str:
    """«example.ru», «www.example.ru/», «http://example.ru» → «http://example.ru/…»."""
    text = (raw or "").strip().strip("<>\"'").strip()
    if not text or " " in text:
        return ""
    if text.startswith("//"):
        text = "http:" + text
    if not re.match(r"^https?://", text, re.I):
        if re.match(r"^[a-z][a-z0-9+.-]*:", text, re.I) and not _DOMAIN_RE.match(text):
            return ""  # mailto:, tel: и прочие не-сайты
        text = "http://" + text
    parts = urlsplit(text)
    if not parts.hostname or "." not in parts.hostname:
        return ""
    return text


def site_domain(url: str | None) -> str:
    """Домен сайта без www — по нему бот понимает, что этот сайт уже проверял."""
    normalized = normalize_url(url)
    if not normalized:
        return ""
    parts = urlsplit(normalized)
    host = (parts.hostname or "").lower().rstrip(".")
    host = host[4:] if host.startswith("www.") else host
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port and port not in (80, 443) else host


_SOCIAL_KINDS = (
    ("instagram", ("instagram.com", "instagr.am")),
    ("vkontakte", ("vk.com", "vk.ru", "vkontakte.ru")),
    ("telegram", ("t.me", "telegram.me")),
    ("whatsapp", ("wa.me", "whatsapp.com")),
)


def _social_kind(url: str) -> str:
    domain = site_domain(url)
    for kind, hosts in _SOCIAL_KINDS:
        if any(domain == h or domain.endswith("." + h) for h in hosts):
            return kind
    return ""


def is_own_site(url: str | None) -> bool:
    domain = site_domain(url)
    if not domain:
        return False
    return not any(domain == d or domain.endswith("." + d) for d in NOT_OWN_SITE)


class Source(Protocol):
    name: str

    def search(self, city: str, category: str) -> AsyncIterator[Company]: ...


async def _get_json(
    session: aiohttp.ClientSession, url: str, source: str, **kwargs: Any
) -> Any:
    try:
        async with session.get(url, timeout=HTTP_TIMEOUT, **kwargs) as resp:
            if resp.status in (401, 403):
                raise SourceError(f"{source}: доступ запрещён (HTTP {resp.status}) — проверь ключ API")
            if resp.status == 429:
                raise SourceError(f"{source}: слишком много запросов (HTTP 429), попробуй позже")
            if resp.status >= 400:
                text = (await resp.text(errors="replace"))[:200]
                raise SourceError(f"{source}: HTTP {resp.status} {text}")
            return await resp.json(content_type=None)
    except aiohttp.ClientError as e:
        raise SourceError(f"{source}: нет связи ({e.__class__.__name__}: {e})") from e
    except TimeoutError as e:
        raise SourceError(f"{source}: не ответил вовремя") from e
    except ValueError as e:  # не JSON
        raise SourceError(f"{source}: непонятный ответ ({e})") from e


# ---------------------------------------------------------------- 2ГИС


def _2gis_website(contact: dict[str, Any]) -> str:
    """Ссылку на сайт 2ГИС отдаёт через свой редирект link.2gis.ru/…?http://сайт."""
    for key in ("url", "value", "text"):
        value = str(contact.get(key) or "").strip()
        if not value:
            continue
        if "link.2gis." in value:
            _, sep, original = value.partition("?")
            if sep and normalize_url(original):
                return normalize_url(original)
            continue
        if normalize_url(value):
            return normalize_url(value)
    return ""


def parse_2gis_item(item: dict[str, Any], category: str, city: str) -> Company:
    website = ""
    phones: list[str] = []
    emails: list[str] = []
    links: dict[str, str] = {}
    for group in item.get("contact_groups") or []:
        for contact in group.get("contacts") or []:
            kind = contact.get("type")
            if kind == "website":
                website = website or _2gis_website(contact)
            elif kind == "phone":
                phone = contact.get("text") or contact.get("print_text") or contact.get("value")
                if phone and phone not in phones:
                    phones.append(str(phone))
            elif kind == "email":
                email = contact.get("value") or contact.get("text")
                if email and email not in emails:
                    emails.append(str(email))
            elif kind in ("telegram", "whatsapp", "vkontakte", "viber", "instagram"):
                link = _2gis_website(contact) or contact.get("value") or contact.get("text") or contact.get("url")
                if link:
                    links.setdefault(kind, str(link))
    rubrics = [r.get("name") for r in item.get("rubrics") or [] if r.get("name")]
    return Company(
        name=item.get("name") or item.get("full_name") or "",
        website=website,
        category=category,
        city=city,
        source="2gis",
        address=item.get("address_name") or item.get("full_address_name") or "",
        phones=phones,
        emails=emails,
        links=links,
        rubrics=rubrics,
        source_id=str(item.get("id") or ""),
    )


class TwoGisSource:
    """Справочник 2ГИС, Places API 3.0: https://docs.2gis.com/ru/api/search/places/overview"""

    name = "2gis"

    def __init__(
        self,
        session: aiohttp.ClientSession,
        key: str,
        *,
        base_url: str = "https://catalog.api.2gis.com",
        page_size: int = 10,
        max_pages: int = 5,
    ):
        self.session = session
        self.key = key
        self.base_url = base_url.rstrip("/")
        self.page_size = page_size
        self.max_pages = max_pages
        self._regions: dict[str, str | None] = {}

    async def _region_id(self, city: str) -> str | None:
        if city in self._regions:
            return self._regions[city]
        region_id = None
        try:
            data = await _get_json(
                self.session,
                f"{self.base_url}/2.0/region/search",
                "2ГИС",
                params={"q": city, "key": self.key},
            )
            items = (data.get("result") or {}).get("items") or []
            if items:
                region_id = str(items[0].get("id") or "") or None
        except SourceError as e:
            log.warning("2ГИС: не нашёл регион %r (%s), ищу с городом в запросе", city, e)
        self._regions[city] = region_id
        return region_id

    async def search(self, city: str, category: str) -> AsyncIterator[Company]:
        region_id = await self._region_id(city)
        for page in range(1, self.max_pages + 1):
            params = {
                "q": category if region_id else f"{category} {city}",
                "type": "branch",
                "fields": "items.contact_groups,items.rubrics,items.address",
                "page": str(page),
                "page_size": str(self.page_size),
                "key": self.key,
            }
            if region_id:
                params["region_id"] = region_id
            data = await _get_json(self.session, f"{self.base_url}/3.0/items", "2ГИС", params=params)
            meta = data.get("meta") or {}
            code = int(meta.get("code") or 200)
            if code == 404:  # «Results not found» — ничего (больше) не нашлось
                return
            if code >= 400:
                message = (meta.get("error") or {}).get("message") or code
                raise SourceError(f"2ГИС: {message}")
            items = (data.get("result") or {}).get("items") or []
            for item in items:
                yield parse_2gis_item(item, category, city)
            total = int((data.get("result") or {}).get("total") or 0)
            if len(items) < self.page_size or page * self.page_size >= total:
                return


# ---------------------------------------------------------------- Яндекс


def parse_yandex_feature(feature: dict[str, Any], category: str, city: str) -> Company:
    props = feature.get("properties") or {}
    meta = props.get("CompanyMetaData") or {}
    phones = [p.get("formatted") for p in meta.get("Phones") or [] if p.get("formatted")]
    rubrics = [c.get("name") for c in meta.get("Categories") or [] if c.get("name")]
    links: dict[str, str] = {}
    for link in meta.get("Links") or []:
        href = str((link or {}).get("href") or "") if isinstance(link, dict) else ""
        kind = _social_kind(href)
        if kind:
            links.setdefault(kind, href)
    return Company(
        name=meta.get("name") or props.get("name") or "",
        website=normalize_url(meta.get("url")),
        category=category,
        city=city,
        source="yandex",
        address=meta.get("address") or props.get("description") or "",
        phones=phones,
        links=links,
        rubrics=rubrics,
        source_id=str(meta.get("id") or ""),
    )


class YandexSource:
    """API поиска по организациям Яндекса: https://yandex.ru/dev/geosearch/doc/ru/"""

    name = "yandex"

    def __init__(
        self,
        session: aiohttp.ClientSession,
        key: str,
        *,
        base_url: str = "https://search-maps.yandex.ru/v1/",
        page_size: int = 50,
        max_pages: int = 3,
    ):
        self.session = session
        self.key = key
        self.base_url = base_url
        self.page_size = page_size
        self.max_pages = max_pages

    async def search(self, city: str, category: str) -> AsyncIterator[Company]:
        for page in range(self.max_pages):
            params = {
                "apikey": self.key,
                "text": f"{category}, {city}",
                "type": "biz",
                "lang": "ru_RU",
                "results": str(self.page_size),
                "skip": str(page * self.page_size),
            }
            data = await _get_json(self.session, self.base_url, "Яндекс", params=params)
            features = data.get("features") or []
            for feature in features:
                yield parse_yandex_feature(feature, category, city)
            if len(features) < self.page_size:
                return


# ---------------------------------------------------------------- OpenStreetMap

# Какие теги OSM соответствуют категории. Ищется по началу слова в названии категории.
OSM_TAGS: list[tuple[tuple[str, ...], list[str]]] = [
    (("стомат", "дантист", "зубн"), ['"amenity"="dentist"', '"healthcare"="dentist"']),
    (("автомойк", "мойк"), ['"amenity"="car_wash"']),
    (("автосервис", "автомастерск", "шиномонтаж", "ремонт авто", "сто "), ['"shop"="car_repair"', '"shop"="tyres"']),
    (
        ("маникюр", "педикюр", "ногт", "nail"),
        ['"shop"="beauty"]["beauty"~"nail"', '"shop"="beauty"]["name"~"ногт|маникюр|nail",i'],
    ),
    (
        ("ресниц", "бров", "лэш", "лаш", "lash", "brow"),
        ['"shop"="beauty"]["beauty"~"lash|brow"', '"shop"="beauty"]["name"~"ресниц|бров|lash|brow",i'],
    ),
    (("эпиляц", "депиляц", "шугар"), ['"shop"="beauty"]["beauty"~"hair_removal|wax|sugar"']),
    (("визаж", "макияж"), ['"shop"="beauty"]["name"~"визаж|макияж|make",i']),
    (("барбер", "barber"), ['"shop"="hairdresser"]["name"~"барбер|barber",i', '"shop"="hairdresser"]["male"="yes"']),
    (("парикмах",), ['"shop"="hairdresser"']),
    (("тату", "татуир", "пирсинг", "tattoo"), ['"shop"="tattoo"']),
    (("массаж", "spa", "спа"), ['"shop"="massage"', '"leisure"="spa"']),
    (("косметолог",), ['"shop"="beauty"]["beauty"~"cosmetic|skin|face"', '"shop"="beauty"]["name"~"косметолог",i']),
    (("салон красоты", "красот"), ['"shop"="beauty"', '"shop"="hairdresser"']),
    (("фитнес", "спортзал", "тренажер", "тренажёр", "йог"), ['"leisure"="fitness_centre"', '"sport"="fitness"']),
    (("кафе", "кофейн"), ['"amenity"="cafe"']),
    (("ресторан",), ['"amenity"="restaurant"']),
    (
        ("медцентр", "медицин", "клиник", "поликлиник"),
        ['"amenity"="clinic"', '"healthcare"="clinic"', '"amenity"="doctors"'],
    ),
    (("юрист", "юридич", "адвокат", "нотари"), ['"office"="lawyer"', '"office"="notary"']),
    (("гостиниц", "отел", "хостел"), ['"tourism"="hotel"', '"tourism"="guest_house"', '"tourism"="hostel"']),
    (("недвижим", "риелтор", "риэлтор"), ['"office"="estate_agent"']),
    (
        ("обучен", "курс", "школ", "репетитор", "учебн"),
        [
            '"amenity"="language_school"',
            '"amenity"="driving_school"',
            '"amenity"="music_school"',
            '"amenity"="training"',
            '"office"="educational_institution"',
        ],
    ),
    (("магазин",), ['"shop"']),
]


def osm_filters(category: str) -> list[str]:
    text = category.lower().replace("ё", "е") + " "
    for stems, tags in OSM_TAGS:
        if any(stem in text for stem in stems):
            return tags
    # Незнакомая категория: ищем по названию организации («Пекарня» → name~"пекарн")
    word = re.sub(r"[^\w-]", "", text.split()[0]) if text.split() else ""
    if len(word) > 5:
        word = word[:-2]
    word = re.sub(r"[\"\\]", "", word)
    return [f'"name"~"{word}",i'] if word else []


def parse_osm_element(element: dict[str, Any], category: str, city: str) -> Company:
    tags = element.get("tags") or {}
    website = tags.get("website") or tags.get("contact:website") or tags.get("url") or ""
    phones = [p.strip() for p in (tags.get("phone") or tags.get("contact:phone") or "").split(";") if p.strip()]
    emails = [e.strip() for e in (tags.get("email") or tags.get("contact:email") or "").split(";") if e.strip()]
    links = {
        kind: tags[key].split(";")[0].strip()
        for kind, key in (
            ("instagram", "contact:instagram"),
            ("telegram", "contact:telegram"),
            ("whatsapp", "contact:whatsapp"),
            ("vkontakte", "contact:vk"),
        )
        if tags.get(key)
    }
    street = " ".join(filter(None, [tags.get("addr:street"), tags.get("addr:housenumber")]))
    return Company(
        name=tags.get("name") or "",
        website=normalize_url(website.split(";")[0]),
        category=category,
        city=city,
        source="osm",
        address=street,
        phones=phones,
        emails=emails,
        links=links,
        source_id=f"{element.get('type')}/{element.get('id')}",
    )


class OsmSource:
    """OpenStreetMap: город ищется через Nominatim, организации — через Overpass API."""

    name = "osm"

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        nominatim_url: str = "https://nominatim.openstreetmap.org/search",
        overpass_url: str = "https://overpass-api.de/api/interpreter",
        user_agent: str = "lead-finder-telegram-bot/1.0",
        max_results: int = 300,
        socials: bool = True,
    ):
        self.session = session
        self.nominatim_url = nominatim_url
        self.overpass_url = overpass_url
        self.headers = {"User-Agent": user_agent}
        self.max_results = max_results
        # Искать и тех, у кого вместо сайта Instagram, VK или Telegram
        self.socials = socials
        self.site_tags = ['"website"', '"contact:website"']
        if socials:
            self.site_tags += ['"contact:instagram"', '"contact:vk"', '"contact:telegram"']
        self._areas: dict[str, str] = {}

    async def _area(self, city: str) -> str:
        """Часть запроса Overpass, которая ограничивает поиск городом."""
        if city in self._areas:
            return self._areas[city]
        params = {"q": city, "format": "jsonv2", "limit": "5", "accept-language": "ru"}
        places = await _get_json(
            self.session, self.nominatim_url, "OpenStreetMap (Nominatim)", params=params, headers=self.headers
        )
        if not places:
            raise SourceError(f"OpenStreetMap: не знаю город «{city}»")
        area = ""
        for place in places:
            if place.get("osm_type") == "relation":
                area = f"area(id:{3600000000 + int(place['osm_id'])})"
                break
        if not area:
            lat, lon = float(places[0]["lat"]), float(places[0]["lon"])
            area = f"around:7000,{lat},{lon}"
        self._areas[city] = area
        return area

    async def search(self, city: str, category: str) -> AsyncIterator[Company]:
        filters = osm_filters(category)
        if not filters:
            return
        area = await self._area(city)
        if area.startswith("area("):
            prefix, scope = f"{area}->.city;", "(area.city)"
        else:
            prefix, scope = "", f"({area})"
        lines = [
            f"nwr[{flt}][{site_tag}]{scope};"
            for flt in filters
            for site_tag in self.site_tags
        ]
        query = f"[out:json][timeout:90];{prefix}({''.join(lines)});out tags {self.max_results};"
        try:
            async with self.session.post(
                self.overpass_url,
                data={"data": query},
                headers=self.headers,
                timeout=aiohttp.ClientTimeout(total=120),
            ) as resp:
                if resp.status in (429, 504):
                    raise SourceError("OpenStreetMap (Overpass) перегружен, попробуй позже")
                if resp.status >= 400:
                    raise SourceError(f"OpenStreetMap (Overpass): HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except aiohttp.ClientError as e:
            raise SourceError(f"OpenStreetMap: нет связи ({e})") from e
        except TimeoutError as e:
            raise SourceError("OpenStreetMap: не ответил вовремя") from e
        except ValueError as e:
            raise SourceError(f"OpenStreetMap: непонятный ответ ({e})") from e
        for element in data.get("elements") or []:
            company = parse_osm_element(element, category, city)
            if company.name and (company.website or (self.socials and company.links)):
                yield company

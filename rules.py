"""Разбор сайта без Claude: по правилам и ключевым словам. Ключ не нужен, денег не стоит.

Анкета та же, что заполняет Claude (SiteObservations), поэтому баллы считаются одинаково.
Но код не понимает текст, а только узнаёт в нём знакомые слова, и поэтому осторожен:
уверенность — не выше средней, а «не видно цен» он пишет, только если прочитал страницы
целиком и слова «цены» на них нет.

Черновики откликов и коммерческое предложение по шаблонам — в letters.py.
"""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any

import letters
from analysis import OutreachDraft, SiteObservations
from spheres import Sphere, find_sphere, normalize

if TYPE_CHECKING:
    from site_check import SiteCheck
    from sources import Company

FULL_TEXT = 1500  # символов: меньше — выводам о компании почти нечем верить
MAX_CONTENT_PROBLEMS = 3

# ---------------------------------------------------------------- что видно в тексте сайта

PRICE_RE = re.compile(r"(\d{1,3}(?:[ .]\d{3})+|\d{2,7})\s*(?:₽|руб|р\.|р\b|₸|тг\b|тенге|byn\b|грн|₴|сом\b|сум\b|\$|€)")
PRICE_WORDS_RE = re.compile(r"\bцен[аыу]?\b|\bпрайс|\bстоимост|\bтариф")
REVIEWS_RE = re.compile(r"\bотзыв")
HOURS_RE = re.compile(
    r"режим работы|часы работы|график работы|время работы|ежедневно|круглосуточно|24/7|без выходных|\bпн\b|понедельник"
    r"|\d{1,2}[:.]\d{2}\s*(?:[-–—]|до)\s*\d{1,2}[:.]\d{2}|\bс\s+\d{1,2}(?:[:.]\d{2})?\s+до\s+\d{1,2}"
)
_STREET = r"(?:ул|улица|пр|пр-т|просп|проспект|пер|переулок|пл|площадь|ш|шоссе|наб|набережная|б-р|бульвар|тракт|проезд|мкр)"
ADDRESS_WORDS_RE = re.compile(rf"\bадрес|как (?:нас найти|добраться|проехать)|\b{_STREET}\b")
_HOUSE = r"\.?,?\s*(?:д\.?\s*|дом\s*)?(\d+)"
# «ул. Баумана, 15», «проспект Мира, 10», «ул. 8 Марта, 3» и «Невский проспект, 10». Название — с большой буквы,
# иначе за адрес сойдёт и «площадь помещения 50»
STREET_RE = re.compile(
    rf"\b(?i:{_STREET})\b\.?\s*(?:им\.?\s+)?((?:\d{{1,3}}(?:-[а-я]{{1,2}})?\s+(?:лет\s+)?)?[А-ЯЁ][А-ЯЁа-яё .-]{{1,40}}?){_HOUSE}"
)
STREET_AFTER_RE = re.compile(rf"\b([А-ЯЁ][А-ЯЁа-яё-]+)\s+(?i:{_STREET})\b{_HOUSE}")
CART_RE = re.compile(r"\bв корзину\b|\bкорзин[аеу]\b|оформить заказ")

NETWORK_RE = re.compile(
    r"\bфилиал"
    r"|\bсеть\s+(?:\w+\s+)?(?:стоматолог|клиник|салон|студи|барбершоп|кафе|кофе|ресторан|магазин|автосервис|автомо|школ|отел|фитнес|центр)"
    r"|\bнаши\s+(?:клиники|салоны|филиалы|магазины|адреса|центры|студии|рестораны|кафе|кофейни|клубы|школы|офисы|отели)\b"
)
LARGE_RE = re.compile(
    r"\bфедеральн\w+ сеть|\b(?:[2-9]\d|\d{3,})\s+(?:филиал|магазин|клиник|салон|ресторан|кафе|офис|клуб|школ|город)"
)

# Строки, где старый год ни о чём плохом не говорит: лицензии, законы, реквизиты, «работаем с 2005 года»
NOT_OLD_RE = re.compile(
    r"лиценз|закон|\bфз\b|постановлен|политик|приказ|огрн|\bинн\b|сертифик|свидетельств|диплом|договор|оферт"
    r"|регистрац|©|\(c\)|copyright|\bгост\b|основан|работаем|\bс\s+20\d\d|опыт|стаж"
)
OLD_KINDS = (
    ("акции", re.compile(r"\bакци[яиюей]|\bскидк|\bраспродаж|спецпредложени")),
    ("цены", re.compile(r"\bцен[аыу]?\b|\bпрайс|\bстоимост")),
    ("новости", re.compile(r"\bновост")),
)
YEAR_RE = re.compile(r"\b(20\d\d)\b")

ROLE_RE = re.compile(r"\b(?:директор|главный врач|главврач|руководитель|основатель\w*|владелец|владелица)\b", re.I)
OWNER_RE = re.compile(r"\b(?:ИП|Индивидуальный предприниматель)\b")
# Чужое имя в подвале сайта: «Разработка сайта — ИП Петров…»
STUDIO_RE = re.compile(r"разработ|создани|продвижен|веб-студ|web|дизайн", re.I)
_WORD = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
# Только именительный падеж: «Ивановича» и «Петровной» не подойдут
_PATRONYMIC = r"[А-ЯЁ][а-яё]*(?:ович|евич|ьич|мич|кич|овна|евна|ична)"
FULL_NAME_RE = re.compile(rf"\b(?:{_WORD}\s+({_WORD})\s+({_PATRONYMIC})|({_WORD})\s+({_PATRONYMIC})\s+{_WORD})\b")


def prices_in(normalized: str) -> list[int]:
    return [int(re.sub(r"\D", "", match.group(1))) for match in PRICE_RE.finditer(normalized)]


def addresses_in(text: str) -> set[str]:
    """Разные адреса на сайте: по их числу видно, одна у компании точка или несколько."""
    matches = [*STREET_RE.finditer(text), *STREET_AFTER_RE.finditer(text)]
    return {f"{normalize(m.group(1)).strip(' .-')} {m.group(2)}" for m in matches}


def business_scale(text: str, normalized: str) -> str:
    if LARGE_RE.search(normalized):
        return "large"
    addresses = len(addresses_in(text))
    if NETWORK_RE.search(normalized) or addresses >= 3:
        return "medium"
    return "small" if addresses else "unknown"


def old_dates(lines: list[str], this_year: int) -> str:
    """«остались акции 2021 года» — если у акций, цен или новостей самый свежий год давно прошёл."""
    years: dict[str, int] = {}
    for line in lines:
        low = normalize(line)
        if len(low) > 200 or NOT_OLD_RE.search(low):
            continue
        found = [int(year) for year in YEAR_RE.findall(low)]
        if not found:
            continue
        for kind, pattern in OLD_KINDS:
            if pattern.search(low):
                years[kind] = max(years.get(kind, 0), *found)
                break
    for kind, _ in OLD_KINDS:
        if kind in years and years[kind] <= this_year - 2:
            return f"остались {kind} {years[kind]} года"
    return ""


def _names(line: str) -> list[str]:
    return [f"{m.group(1) or m.group(3)} {m.group(2) or m.group(4)}" for m in FULL_NAME_RE.finditer(line)]


def contact_person(lines: list[str]) -> str:
    """Имя и отчество владельца или руководителя. Если непонятно, чьё это имя, лучше промолчать."""
    for index, line in enumerate(lines):
        if STUDIO_RE.search(line):
            continue
        names = _names(line)
        if len(names) == 1 and (OWNER_RE.search(line) or ROLE_RE.search(line)):
            return names[0]
        if names or not ROLE_RE.search(line) or len(line) > 60:
            continue
        # «Директор» отдельной строкой: имя рядом, но только если сосед с именем один
        around = [name for near in lines[max(0, index - 1) : index] + lines[index + 1 : index + 2] for name in _names(near)]
        if len(around) == 1:
            return around[0]
    return ""


_GENERIC_TITLE_RE = re.compile(
    r"\b(?:главная|home|официальн|добро пожаловать|купить|заказать|цен[аы]|недорого|услуг|запис|доставк|лучш|в городе)"
)


def company_name(check: SiteCheck, sphere: Sphere) -> str:
    """Название с сайта — для проверки по ссылке, когда справочник его не подсказал."""
    quoted = re.search(r"((?:[А-ЯЁA-Z][\w-]*(?:\s+[а-яёa-z][\w-]*){0,2}\s+)?[«\"“][^»\"”]{2,40}[»\"”])", check.title)
    if quoted:
        return quoted.group(1).strip("«»\"“” ") if quoted.group(1)[0] in "«\"“" else quoted.group(1)
    if footer := re.search(r"(?:©|\(c\))\s*([^\n]{3,120})", check.text, re.I):
        name = re.sub(r"(?:19|20)\d\d(?:\s*[-–—]\s*(?:(?:19|20)\d\d|н\.?\s?в\.?))?\s*(?:гг?\.?\b)?", " ", footer.group(1))
        name = re.split(r"[.,|;]|все права|политик|разработ|создани|copyright", name, flags=re.I)[0].strip(" -–—")
        if 2 <= len(name) <= 50 and re.search(r"[^\W\d_]{2}", name):
            return " ".join(name.split())
    parts = [part.strip() for part in re.split(r"\s+[|–—-]\s+|\s*\|\s*|:\s", check.title) if part.strip()]
    own = [
        part
        for part in parts
        if len(part.split()) <= 4
        and not _GENERIC_TITLE_RE.search(normalize(part))
        and not (sphere.stems and sphere.pattern.search(normalize(part)))
    ]
    if own:
        return own[0]
    return parts[0] if len(parts) == 1 and len(parts[0]) <= 40 else ""


# ---------------------------------------------------------------- анкета

HOW_TO_REACH = {
    "online": "Заказать можно прямо на сайте.",
    "form": "Заявку можно оставить через форму на сайте.",
    "messenger": "Написать можно в мессенджер.",
    "phone_only": "Обратиться можно только по телефону.",
    "none": "Как обратиться, на сайте не видно.",
    "unknown": "Обратиться можно по почте.",
}


def booking_method(check: SiteCheck, sphere: Sphere, normalized: str) -> str:
    if check.booking or (sphere.booking != "запись" and CART_RE.search(normalized)):
        return "online"
    if check.lead_capture:
        return "form"
    if {"telegram", "whatsapp", "max", "viber"} & set(check.messengers):
        return "messenger"
    if check.phones:
        return "phone_only"
    return "unknown" if check.emails else "none"


def content_problems(check: SiteCheck, sphere: Sphere, normalized: str, old: str) -> list[str]:
    """Чего не хватает в содержании сайта. Технические проблемы находит scoring.py."""
    problems = [old] if old else []
    if check.text_cut or len(check.text) < FULL_TEXT:
        return problems  # видели не всё: «не видно» здесь ничего не доказывает
    if sphere.prices and not PRICE_RE.search(normalized) and not PRICE_WORDS_RE.search(normalized):
        problems.append("не видно цен")
    if not REVIEWS_RE.search(normalized):
        problems.append("не видно отзывов")
    if sphere.booking and not HOURS_RE.search(normalized):
        problems.append("не указаны часы работы")
    if sphere.booking and not ADDRESS_WORDS_RE.search(normalized):
        problems.append("не видно адреса")
    return problems[:MAX_CONTENT_PROBLEMS]


def site_offers(check: SiteCheck, sphere: Sphere, problems: list[str]) -> list[str]:
    """Что предложить по содержанию. Формы, онлайн-запись и скорость предлагает scoring.py."""
    offers = []
    if not check.telegram_bot:
        offers.append(f"Telegram-бот: {', '.join(sphere.ideas[:2])}")
    if any(problem.startswith("остались") for problem in problems):
        offers.append("Обновление сайта")
    if "не видно цен" in problems:
        offers.append("Понятный прайс на сайте")
    if "не видно отзывов" in problems:
        offers.append("Блок с отзывами")
    return (offers + ["Доработка сайта под заявки с телефона"])[:3]


def observe(company: Company, check: SiteCheck, this_year: int) -> SiteObservations:
    normalized = normalize(check.text)
    lines = check.text.splitlines()
    sphere = find_sphere(
        (10, company.category),
        (6, " ".join(company.rubrics)),
        (4, company.name),
        (4, check.title),
        (2, check.description),
        (0.5, check.text),
    )
    if check.booking:
        sphere = sphere.with_booking()
    method = booking_method(check, sphere, normalized)
    services = [title for stems, title in sphere.services if re.search(rf"\b(?:{stems})", normalized)][:6]
    prices = prices_in(normalized)
    scale = business_scale(check.text, normalized)
    old = old_dates(lines, this_year)
    problems = content_problems(check, sphere, normalized, old)
    top_price = max(prices, default=0)
    rich = top_price >= 50_000 or (sphere.high_value and (scale in ("medium", "large") or top_price >= 10_000))

    reach = HOW_TO_REACH[method]
    if check.booking:
        reach = f"Есть онлайн-{sphere.booking or 'запись'}."
    summary = (f"На сайте: {', '.join(services)}. " if services else "") + reach

    return SiteObservations(
        company_name=company_name(check, sphere),
        industry=company.category or sphere.title,
        services=services,
        booking_method=method,
        booking_relevant=bool(sphere.booking),
        has_clear_cta=bool(check.cta),
        has_prices=bool(prices),
        repetitive_requests=sphere.repetitive and method != "online" and not check.telegram_bot,
        automation_ideas=[] if check.telegram_bot else list(sphere.ideas),
        business_scale=scale,
        commercial_potential="high" if rich else "medium",
        site_outdated=bool(old) or bool(check.copyright_year and check.copyright_year <= this_year - 3),
        problems=problems,
        offers=site_offers(check, sphere, problems),
        contact_person=contact_person(lines),
        confidence="medium" if len(check.text) >= FULL_TEXT and sphere.key != "other" else "low",
        summary=summary,
    )


class Rules:
    """Замена Claude, когда ключа нет."""

    name = ""  # шаблон готов сразу, «⏳ … пишет» показывать незачем
    about = "Сайты разбираю по правилам, письма — по шаблонам (без Claude, бесплатно)"

    async def analyze_site(self, company: Company, check: SiteCheck) -> SiteObservations:
        return observe(company, check, datetime.date.today().year)

    async def outreach_drafts(self, lead: dict[str, Any], about_me: str) -> list[OutreachDraft]:
        return letters.outreach_drafts(lead, about_me)

    async def proposal(self, lead: dict[str, Any], about_me: str) -> str:
        return letters.proposal(lead, about_me)

    async def close(self) -> None:
        pass

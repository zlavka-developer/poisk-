"""Поддельные сайты компаний и поддельный Claude для тестов."""

from __future__ import annotations

import datetime

from aiohttp import web

from claude_ai import OutreachDraft, SiteObservations
from site_check import SiteCheck

THIS_YEAR = datetime.date.today().year

FILLER = (
    "Мы заботимся о здоровье ваших зубов и принимаем взрослых и детей. "
    "Опытные врачи, современное оборудование, гарантия на лечение. "
) * 6

BAD_HOME = f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Стоматология «Пример» — лечение зубов</title></head>
<body>
<div class="menu"><a href="/">Главная</a> <a href="/uslugi">Услуги и цены</a> <a href="/contacts">Контакты</a></div>
<h1>Стоматология «Пример»</h1>
<p>Лечение кариеса, протезирование, имплантация, детская стоматология. Работаем с 2005 года.</p>
<p>Запись по телефону: +7 (843) 123-45-67</p>
<p>{FILLER}</p>
<p>© 2018 Стоматология «Пример»</p>
</body></html>"""

BAD_CONTACTS = """<html><head><meta charset="utf-8"></head><body>
<h1>Контакты</h1><p>Казань, ул. Пушкина, 1. Почта: info@example-dent.ru</p>
<p>Режим работы: ежедневно с 9 до 21. Звоните, мы всегда рады помочь вам.</p>
</body></html>"""

BAD_SERVICES = """<html><head><meta charset="utf-8"></head><body>
<h1>Услуги и цены</h1><p>Лечение кариеса — от 3000 ₽. Чистка зубов — 4500 ₽. Имплантация — по запросу.</p>
</body></html>"""

GOOD_HOME = f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Клиника «Улыбка»</title>
<meta name="description" content="Стоматология в Казани: лечение и имплантация">
<link rel="stylesheet" href="/style.css">
<script src="https://mc.yandex.ru/metrika/tag.js"></script>
<script src="https://w123.yclients.com/widgetJS"></script>
</head><body>
<a class="btn" href="#form">Записаться онлайн</a>
<a href="tel:+78431234567">+7 (843) 123-45-67</a>
<a href="mailto:hello@smile.example">hello@smile.example</a>
<a href="https://t.me/smile_clinic_bot">Наш бот в Telegram</a>
<a href="https://wa.me/78431234567">WhatsApp</a>
<form action="/send" id="form">
  <input type="text" name="name" placeholder="Имя">
  <input type="tel" name="phone" placeholder="Телефон">
  <button type="submit">Оставить заявку</button>
</form>
<form action="/search"><input type="search" name="q"></form>
<p>{FILLER}</p>
<p>© 2015–{THIS_YEAR} Клиника «Улыбка»</p>
</body></html>"""


def bad_site_app() -> web.Application:
    app = web.Application()
    pages = {"/": BAD_HOME, "/contacts": BAD_CONTACTS, "/uslugi": BAD_SERVICES}

    async def page(request: web.Request) -> web.Response:
        return web.Response(text=pages[request.path], content_type="text/html")

    for path in pages:
        app.router.add_get(path, page)
    return app


def good_site_app() -> web.Application:
    app = web.Application()

    async def home(request):
        return web.Response(text=GOOD_HOME, content_type="text/html")

    async def css(request):
        return web.Response(text="body{margin:0} @media (max-width: 768px) { .menu { display:none } }", content_type="text/css")

    async def robots(request):
        return web.Response(text="User-agent: *\nDisallow: /admin\n", content_type="text/plain")

    app.router.add_get("/", home)
    app.router.add_get("/style.css", css)
    app.router.add_get("/robots.txt", robots)
    return app


def example_check(**overrides) -> SiteCheck:
    """Сайт как в примере из ролика: нет viewport, форм, призывов и онлайн-записи."""
    data = dict(
        url="http://example-dent.ru/",
        final_url="https://example-dent.ru/",
        ok=True,
        https=True,
        ssl_valid=True,
        seconds=1.2,
        html_bytes=120_000,
        title="Стоматология «Пример»",
        description="",
        viewport="",
        phones=["+7 (843) 123-45-67"],
        emails=["info@example-dent.ru"],
        robots_txt=True,
        text="текст " * 400,
    )
    data.update(overrides)
    return SiteCheck(**data)


def good_check() -> SiteCheck:
    return example_check(
        viewport="width=device-width, initial-scale=1",
        description="Стоматология в Казани",
        responsive_css=True,
        forms=1,
        cta=["Записаться онлайн"],
        tel_links=True,
        booking=["YCLIENTS"],
        messengers={"telegram": "https://t.me/clinic", "whatsapp": "https://wa.me/7843"},
        telegram_bot="https://t.me/clinic_bot",
        analytics=["Яндекс Метрика"],
        seconds=0.8,
    )


def observations(**overrides) -> SiteObservations:
    data = dict(
        company_name="Стоматология «Пример»",
        industry="стоматология",
        services=["лечение кариеса", "имплантация"],
        booking_method="phone_only",
        booking_relevant=True,
        has_clear_cta=False,
        has_prices=True,
        repetitive_requests=True,
        automation_ideas=["запись к врачу", "напоминания о визите"],
        business_scale="medium",
        commercial_potential="high",
        site_outdated=False,
        problems=["запись только по телефону"],
        offers=["Онлайн-запись", "Telegram-бот для записи", "Адаптивный сайт"],
        contact_person="",
        confidence="high",
        summary="Стоматология с устаревшим сайтом, запись только по телефону.",
    )
    data.update(overrides)
    return SiteObservations(**data)


GOOD_OBSERVATIONS = dict(
    company_name="Клиника «Улыбка»",
    booking_method="online",
    repetitive_requests=False,
    automation_ideas=[],
    problems=[],
    offers=["Telegram-бот"],
    commercial_potential="medium",
    summary="Современный сайт с онлайн-записью.",
)


class FakeClaude:
    """Вместо Claude API: «читает» сайт по его заголовку."""

    model = "fake-claude"

    def __init__(self):
        self.analyzed: list[str] = []
        self.drafts_calls = 0
        self.proposal_calls = 0
        self.about_me: list[str] = []

    async def analyze_site(self, company, check):
        self.analyzed.append(check.final_url)
        if "Улыбка" in check.title:
            return observations(**GOOD_OBSERVATIONS)
        return observations()

    async def outreach_drafts(self, lead, about_me):
        self.drafts_calls += 1
        self.about_me.append(about_me)
        return [
            OutreachDraft(approach="Через проблему", text=f"Здравствуйте! Посмотрел сайт {lead['url']} <b>"),
            OutreachDraft(approach="Через выгоду", text="Вариант 2"),
            OutreachDraft(approach="Коротко", text="Вариант 3"),
        ]

    async def proposal(self, lead, about_me):
        self.proposal_calls += 1
        return "Коммерческое предложение\n1. Мобильная версия — [стоимость]"

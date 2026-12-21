"""Поддельные сайты компаний и поддельный Claude для тестов."""

from __future__ import annotations

import datetime

from aiohttp import web

from analysis import OutreachDraft, SiteObservations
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

    name = "Claude"
    about = "Модель Claude: fake-claude"

    def __init__(self):
        self.analyzed: list[str] = []
        self.drafts_calls = 0
        self.proposal_calls = 0
        self.about_me: list[str] = []
        self.contexts: list[dict] = []

    async def analyze_site(self, company, check):
        self.analyzed.append(check.final_url)
        if "Улыбка" in check.title:
            return observations(**GOOD_OBSERVATIONS)
        return observations()

    async def outreach_drafts(self, lead, about_me):
        self.drafts_calls += 1
        self.about_me.append(about_me)
        self.contexts.append(lead)
        return [
            OutreachDraft(approach="Через проблему", text=f"Здравствуйте! Посмотрел сайт {lead['url']} <b>"),
            OutreachDraft(approach="Через выгоду", text="Вариант 2"),
            OutreachDraft(approach="Коротко", text="Вариант 3"),
        ]

    async def proposal(self, lead, about_me):
        self.proposal_calls += 1
        return "Коммерческое предложение\n1. Мобильная версия — [стоимость]"

    async def close(self):
        pass


# ---------------------------------------------------------------- соцсети мастеров

INSTAGRAM_USERS = {
    "nails_kazan": {
        "full_name": "Маникюр Казань | Анна",
        "biography": "Маникюр • педикюр • гель-лак\nЗапись в директ 💅\nСвободные окошки — в сторис",
        "edge_followed_by": {"count": 2400},
        "category_name": "Nail Salon",
        "is_business_account": True,
        "bio_links": [],
        "external_url": None,
        "business_phone_number": "",
    },
    "online_brows": {
        "full_name": "Брови и ресницы",
        "biography": "Архитектура бровей, ламинирование ресниц. Онлайн-запись по ссылке 👇",
        "edge_followed_by": {"count": 800},
        "category_name": "",
        "is_business_account": False,
        "bio_links": [{"url": "https://n123.yclients.com/company/1"}],
        "external_url": "https://n123.yclients.com/company/1",
        "business_phone_number": "+79990001122",
    },
}

INSTAGRAM_HTML = """<html><head>
<meta property="og:title" content="Лена Мастер (@html_only) • Instagram photos and videos">
<meta name="description" content="1,234 Followers, 56 Following, 78 Posts - Лена Мастер (@html_only) on Instagram: &quot;Наращивание ресниц. Запись в лс&quot;">
</head><body></body></html>"""

VK_PAGES = {
    "lak_studio": (
        "Студия маникюра «Лак» | ВКонтакте",
        "Маникюр и педикюр в центре Казани. Запись в личные сообщения группы или по телефону +7 999 000-11-22",
        "3 512 подписчиков",
    ),
    "clinic": ("Клиника «Улыбка»", "Стоматология. Запись по телефону.", "1 200 подписчиков"),
}

TELEGRAM_PAGE = """<html><body>
<div class="tgme_page_title"><span dir="auto">Брови Казань — Мария</span></div>
<div class="tgme_page_extra">1 024 subscribers</div>
<div class="tgme_page_description">Оформление и ламинирование бровей ✨<br>Пишите <a href="https://t.me/maria_brows">@maria_brows</a> — подберу время</div>
</body></html>"""


class SocialSite:
    """Instagram (/ig), VK (/vk) и Telegram (/tg) на одном тестовом сервере."""

    def __init__(self):
        self.requests: list[str] = []

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self.log])
        app.router.add_get("/ig/api/v1/users/web_profile_info/", self.instagram_api)
        app.router.add_get("/ig/{name}/", self.instagram_page)
        app.router.add_get("/accounts/login/", self.login)
        app.router.add_get("/login", self.login)
        app.router.add_get("/vk/{name}", self.vk)
        app.router.add_get("/tg/{name}", self.telegram)
        return app

    @web.middleware
    async def log(self, request, handler):
        self.requests.append(request.path_qs)
        return await handler(request)

    async def instagram_api(self, request):
        if request.headers.get("X-IG-App-ID") != "936619743392459":
            return web.json_response({"message": "useragent mismatch", "status": "fail"}, status=400)
        name = request.query.get("username", "")
        if name in INSTAGRAM_USERS:
            return web.json_response({"data": {"user": INSTAGRAM_USERS[name]}, "status": "ok"})
        if name == "closed_master":
            raise web.HTTPFound(f"/accounts/login/?next=/{name}/")
        if name in ("html_only", "generic_wall"):
            return web.json_response({"message": "Please wait a few minutes", "status": "fail"}, status=401)
        return web.json_response({"message": "", "status": "fail"}, status=404)

    async def instagram_page(self, request):
        name = request.match_info["name"]
        if name == "html_only":
            return web.Response(text=INSTAGRAM_HTML, content_type="text/html")
        if name == "generic_wall":  # общая страница входа вместо профиля
            return web.Response(
                text='<html><head><meta name="description" content="Create an account or log in to Instagram">'
                "</head></html>",
                content_type="text/html",
            )
        if name == "closed_master":
            raise web.HTTPFound(f"/accounts/login/?next=/{name}/")
        raise web.HTTPNotFound()

    async def login(self, request):
        return web.Response(text="<html><body>Войдите в аккаунт</body></html>", content_type="text/html")

    async def vk(self, request):
        name = request.match_info["name"]
        if name == "closed":
            raise web.HTTPFound("/login?u=2")
        if name not in VK_PAGES:
            raise web.HTTPNotFound()
        title, description, followers = VK_PAGES[name]
        return web.Response(
            text=f"""<html><head><title>{title}</title>
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
</head><body><div class="header">{followers}</div></body></html>""",
            content_type="text/html",
        )

    async def telegram(self, request):
        if request.match_info["name"] == "brovi_kzn":
            return web.Response(text=TELEGRAM_PAGE, content_type="text/html")
        return web.Response(text="<html><body><div class='tgme_page_action'>Download</div></body></html>", content_type="text/html")


def social_reader(fetcher, server=None, **overrides):
    """SocialReader, который ходит на тестовый сервер вместо настоящих соцсетей."""
    from social import SocialReader

    options: dict = {"instagram_pause": 0}
    if server is not None:
        options.update(
            instagram=str(server.make_url("/ig")),
            vk=str(server.make_url("/vk")),
            telegram=str(server.make_url("/tg")),
        )
    options.update(overrides)
    return SocialReader(fetcher, **options)

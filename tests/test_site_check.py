"""Проверка сайтов на локальных поддельных сайтах — интернет не нужен."""

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from site_check import (
    FetchError,
    SiteFetcher,
    analyze_html,
    check_site,
    copyright_year,
    decode_html,
    make_session,
)
from tests.fakes import THIS_YEAR, bad_site_app, good_site_app


@pytest.fixture
async def session():
    s = make_session(allow_private=True)
    yield s
    await s.close()


@pytest.fixture
async def bad_site():
    server = TestServer(bad_site_app())
    await server.start_server()
    yield server
    await server.close()


@pytest.fixture
async def good_site():
    server = TestServer(good_site_app())
    await server.start_server()
    yield server
    await server.close()


async def test_bad_site(session, bad_site):
    check = await check_site(str(bad_site.make_url("/")), SiteFetcher(session, allow_private=True))

    assert check.ok, check.error
    assert not check.https
    assert check.viewport == "" and not check.mobile_viewport
    assert check.forms == 0 and not check.form_widgets
    assert check.cta == []
    assert check.booking == []
    assert check.messengers == {}
    assert not check.robots_txt
    assert check.analytics == []
    assert check.copyright_year == 2018
    assert "+7 (843) 123-45-67" in check.phones
    # почта нашлась на странице «Контакты»
    assert "info@example-dent.ru" in check.emails
    assert len(check.pages) == 3
    assert "Лечение кариеса — от 3000 ₽" in check.text
    assert check.title.startswith("Стоматология")


async def test_good_site(session, good_site):
    check = await check_site(str(good_site.make_url("/")), SiteFetcher(session, allow_private=True))

    assert check.ok, check.error
    assert check.mobile_viewport
    assert check.responsive_css  # @media нашлось в /style.css
    assert check.forms == 1  # форма поиска не считается
    assert "Записаться онлайн" in check.cta and "Оставить заявку" in check.cta
    assert "YCLIENTS" in check.booking
    assert check.telegram_bot == "https://t.me/smile_clinic_bot"
    assert set(check.messengers) == {"telegram", "whatsapp"}
    assert check.tel_links and "+78431234567" in check.phones
    assert "hello@smile.example" in check.emails
    assert "Яндекс Метрика" in check.analytics
    assert check.robots_txt
    assert check.copyright_year == THIS_YEAR
    assert check.description


async def test_redirects_and_404(session):
    app = web.Application()

    async def old(request):
        raise web.HTTPMovedPermanently("/new")

    async def new(request):
        return web.Response(text="<html><body>" + "Текст страницы. " * 20 + "</body></html>", content_type="text/html")

    async def missing(request):
        raise web.HTTPNotFound()

    app.router.add_get("/old", old)
    app.router.add_get("/new", new)
    app.router.add_get("/missing", missing)
    server = TestServer(app)
    await server.start_server()
    try:
        fetcher = SiteFetcher(session, allow_private=True)
        page = await fetcher.fetch(str(server.make_url("/old")))
        assert page.url.endswith("/new") and page.redirects == [page.url]

        check = await check_site(str(server.make_url("/missing")), fetcher)
        assert not check.ok and "404" in check.error
    finally:
        await server.close()


async def test_dead_site(session):
    check = await check_site("http://127.0.0.1:9/", SiteFetcher(session, allow_private=True))
    assert not check.ok
    assert check.error


async def test_internal_addresses_are_refused():
    session = make_session()
    try:
        fetcher = SiteFetcher(session)
        with pytest.raises(FetchError, match="внутренней сети"):
            await fetcher.fetch("http://127.0.0.1:8080/")
        with pytest.raises(FetchError, match="внутренней сети"):
            await fetcher.fetch("http://169.254.169.254/latest/meta-data/")
        with pytest.raises(FetchError):  # имя, которое указывает на 127.0.0.1
            await fetcher.fetch("http://localhost:8080/")
    finally:
        await session.close()


def test_decode_cp1251():
    html = '<html><head><meta charset="windows-1251"></head><body>Привет</body></html>'
    assert "Привет" in decode_html(html.encode("cp1251"), "text/html")
    assert "Привет" in decode_html(html.encode("cp1251"), "")
    # кодировка не указана: utf-8 не подошла — пробуем cp1251
    assert "Привет" in decode_html("<p>Привет</p>".encode("cp1251"), "text/html")


def test_copyright_year():
    assert copyright_year("© 2012–2019 ООО «Ромашка»") == 2019
    assert copyright_year("Copyright (c) 2021 Company") == 2021
    assert copyright_year("2016 © Все права защищены") == 2016
    assert copyright_year("Работаем с 1999 года") is None
    assert copyright_year(f"© {THIS_YEAR + 3}") is None


def test_search_and_login_forms_are_not_lead_forms():
    html = """<html><body>
    <form role="search"><input type="text" name="q"></form>
    <form><input type="text" name="login"><input type="password" name="password"></form>
    <form><input type="text" name="s" placeholder="Поиск"></form>
    <form><textarea name="message"></textarea></form>
    </body></html>"""
    facts = analyze_html(html, "https://example.ru/")
    assert facts.forms == 1


def test_viewport_with_fixed_width_is_not_mobile():
    facts = analyze_html('<meta name="viewport" content="width=1200">', "https://example.ru/")
    assert facts.viewport == "width=1200"

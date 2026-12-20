"""Справочники 2ГИС, Яндекс и OpenStreetMap на поддельных серверах."""

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from sources import (
    OsmSource,
    SourceError,
    TwoGisSource,
    YandexSource,
    is_own_site,
    normalize_url,
    osm_filters,
    site_domain,
)


@pytest.fixture
async def session():
    s = aiohttp.ClientSession()
    yield s
    await s.close()


async def start(app: web.Application) -> TestServer:
    server = TestServer(app)
    await server.start_server()
    return server


def test_urls():
    assert normalize_url("example.ru") == "http://example.ru"
    assert normalize_url(" https://www.example.ru/page ") == "https://www.example.ru/page"
    assert normalize_url("//example.ru") == "http://example.ru"
    assert normalize_url("стоматология.рф") == "http://стоматология.рф"
    assert normalize_url("mailto:info@example.ru") == ""
    assert normalize_url("localhost") == ""
    assert normalize_url("") == ""
    assert site_domain("https://WWW.Example.ru/about") == "example.ru"
    assert site_domain("http://example.ru:8080/") == "example.ru:8080"
    assert is_own_site("example.ru")
    assert not is_own_site("https://vk.com/clinic")
    assert not is_own_site("https://n123.yclients.com/company/1")
    assert not is_own_site("")


async def test_2gis(session):
    requests = []

    async def region(request):
        assert request.query["q"] == "Казань" and request.query["key"] == "KEY"
        return web.json_response({"meta": {"code": 200}, "result": {"items": [{"id": "21", "name": "Казань"}]}})

    async def items(request):
        requests.append(dict(request.query))
        page = int(request.query["page"])
        if page == 1:
            return web.json_response(
                {
                    "meta": {"code": 200},
                    "result": {
                        "total": 3,
                        "items": [
                            {
                                "id": "1",
                                "name": "Стоматология «Пример»",
                                "address_name": "Пушкина, 1",
                                "rubrics": [{"name": "Стоматологические клиники"}],
                                "contact_groups": [
                                    {
                                        "contacts": [
                                            {
                                                "type": "website",
                                                "value": "http://link.2gis.ru/1.2/ABC/webapi/xyz?http://example-dent.ru",
                                                "text": "example-dent.ru",
                                            },
                                            {"type": "phone", "value": "+78431234567", "text": "+7 (843) 123-45-67"},
                                            {"type": "email", "value": "info@example-dent.ru"},
                                            {"type": "telegram", "value": "clinic", "url": "https://t.me/clinic"},
                                        ]
                                    }
                                ],
                            },
                            {
                                "id": "2",
                                "name": "Без сайта",
                                "contact_groups": [
                                    {
                                        "contacts": [
                                            {"type": "phone", "text": "+7 1"},
                                            {
                                                "type": "instagram",
                                                "value": "https://instagram.com/bez_saita",
                                                "url": "http://link.2gis.ru/1.2/X/webapi/y?https://instagram.com/bez_saita",
                                            },
                                        ]
                                    }
                                ],
                            },
                        ],
                    },
                }
            )
        return web.json_response(
            {
                "meta": {"code": 200},
                "result": {
                    "total": 3,
                    "items": [
                        {
                            "id": "3",
                            "name": "Клиника 2",
                            "contact_groups": [
                                {"contacts": [{"type": "website", "url": "https://clinic2.ru", "value": "x"}]}
                            ],
                        }
                    ],
                },
            }
        )

    app = web.Application()
    app.router.add_get("/2.0/region/search", region)
    app.router.add_get("/3.0/items", items)
    server = await start(app)
    try:
        source = TwoGisSource(session, "KEY", base_url=str(server.make_url("")), page_size=2)
        companies = [c async for c in source.search("Казань", "Стоматология")]
    finally:
        await server.close()

    assert [c.name for c in companies] == ["Стоматология «Пример»", "Без сайта", "Клиника 2"]
    first = companies[0]
    assert first.website == "http://example-dent.ru"
    assert first.phones == ["+7 (843) 123-45-67"]
    assert first.emails == ["info@example-dent.ru"]
    assert first.links == {"telegram": "https://t.me/clinic"}
    assert first.rubrics == ["Стоматологические клиники"]
    assert first.city == "Казань" and first.category == "Стоматология" and first.source == "2gis"
    assert companies[1].website == "" and companies[1].links == {"instagram": "https://instagram.com/bez_saita"}
    assert companies[2].website == "https://clinic2.ru"
    assert requests[0]["region_id"] == "21" and requests[0]["q"] == "Стоматология"
    assert requests[0]["type"] == "branch" and "items.contact_groups" in requests[0]["fields"]
    assert len(requests) == 2


async def test_2gis_not_found_and_bad_key(session):
    async def region(request):
        return web.json_response({"meta": {"code": 404}})

    async def items(request):
        if request.query["key"] == "BAD":
            return web.json_response({"meta": {"code": 403, "error": {"message": "Invalid key"}}}, status=403)
        # без региона город уходит в сам запрос
        assert request.query["q"] == "Пекарня Казань"
        return web.json_response({"meta": {"code": 404, "error": {"message": "Results not found"}}})

    app = web.Application()
    app.router.add_get("/2.0/region/search", region)
    app.router.add_get("/3.0/items", items)
    server = await start(app)
    try:
        good = TwoGisSource(session, "KEY", base_url=str(server.make_url("")))
        assert [c async for c in good.search("Казань", "Пекарня")] == []
        bad = TwoGisSource(session, "BAD", base_url=str(server.make_url("")))
        with pytest.raises(SourceError, match="ключ"):
            [c async for c in bad.search("Казань", "Пекарня")]
    finally:
        await server.close()


async def test_yandex(session):
    seen = []

    async def search(request):
        seen.append(dict(request.query))
        skip = int(request.query["skip"])
        features = []
        if skip == 0:
            features = [
                {
                    "properties": {
                        "name": "Автосервис «Мотор»",
                        "description": "Казань, ул. Ленина, 5",
                        "CompanyMetaData": {
                            "id": "123",
                            "name": "Автосервис «Мотор»",
                            "address": "Казань, ул. Ленина, 5",
                            "url": "http://motor-kzn.ru/",
                            "Phones": [{"type": "phone", "formatted": "+7 (843) 555-55-55"}],
                            "Categories": [{"class": "auto", "name": "Автосервис"}],
                            "Links": [
                                {"type": "self", "href": "http://motor-kzn.ru/"},
                                {"type": "social", "aref": "#instagram", "href": "https://www.instagram.com/motor_kzn/"},
                                {"type": "social", "aref": "#vkontakte", "href": "https://vk.com/motor_kzn"},
                            ],
                        },
                    }
                }
            ] * 2
        return web.json_response({"type": "FeatureCollection", "features": features})

    app = web.Application()
    app.router.add_get("/v1/", search)
    server = await start(app)
    try:
        source = YandexSource(session, "YKEY", base_url=str(server.make_url("/v1/")), page_size=2)
        companies = [c async for c in source.search("Казань", "Автосервис")]
    finally:
        await server.close()

    assert len(companies) == 2
    company = companies[0]
    assert company.website == "http://motor-kzn.ru/"
    assert company.links == {"instagram": "https://www.instagram.com/motor_kzn/", "vkontakte": "https://vk.com/motor_kzn"}
    assert company.phones == ["+7 (843) 555-55-55"]
    assert company.address == "Казань, ул. Ленина, 5"
    assert company.rubrics == ["Автосервис"]
    assert seen[0]["text"] == "Автосервис, Казань" and seen[0]["type"] == "biz" and seen[0]["apikey"] == "YKEY"
    assert [s["skip"] for s in seen] == ["0", "2"]


async def test_osm(session):
    queries = []

    async def nominatim(request):
        assert request.headers["User-Agent"].startswith("lead-finder")
        return web.json_response(
            [
                {"osm_type": "node", "osm_id": 1, "lat": "55.79", "lon": "49.12"},
                {"osm_type": "relation", "osm_id": 3_000_000, "lat": "55.79", "lon": "49.12"},
            ]
        )

    async def overpass(request):
        queries.append((await request.post())["data"])
        return web.json_response(
            {
                "elements": [
                    {
                        "type": "node",
                        "id": 10,
                        "tags": {
                            "name": "Зубной доктор",
                            "website": "https://zub.example",
                            "phone": "+7 843 111-11-11; +7 843 222-22-22",
                            "addr:street": "улица Баумана",
                            "addr:housenumber": "7",
                            "contact:telegram": "https://t.me/zub",
                        },
                    },
                    {"type": "way", "id": 11, "tags": {"name": "Без сайта"}},
                    {"type": "node", "id": 12, "tags": {"name": "Ногти", "contact:instagram": "nails_kzn;other"}},
                ]
            }
        )

    app = web.Application()
    app.router.add_get("/search", nominatim)
    app.router.add_post("/api/interpreter", overpass)
    server = await start(app)
    try:
        source = OsmSource(
            session,
            nominatim_url=str(server.make_url("/search")),
            overpass_url=str(server.make_url("/api/interpreter")),
        )
        companies = [c async for c in source.search("Казань", "Стоматология")]
    finally:
        await server.close()

    assert len(companies) == 2
    company = companies[0]
    assert company.name == "Зубной доктор" and company.website == "https://zub.example"
    assert company.phones == ["+7 843 111-11-11", "+7 843 222-22-22"]
    assert company.address == "улица Баумана 7"
    assert company.links == {"telegram": "https://t.me/zub"}
    # Мастер без сайта, но с Instagram
    master = companies[1]
    assert master.website == "" and master.links == {"instagram": "nails_kzn"}
    query = queries[0]
    assert "area(id:3603000000)->.city;" in query
    assert 'nwr["amenity"="dentist"]["website"](area.city);' in query
    assert 'nwr["amenity"="dentist"]["contact:instagram"](area.city);' in query

    # check_socials: false — ищем только тех, у кого есть сайт
    server = await start(app)
    try:
        source = OsmSource(
            session,
            nominatim_url=str(server.make_url("/search")),
            overpass_url=str(server.make_url("/api/interpreter")),
            socials=False,
        )
        companies = [c async for c in source.search("Казань", "Маникюр")]
    finally:
        await server.close()
    assert [c.name for c in companies] == ["Зубной доктор"]
    assert "contact:instagram" not in queries[-1]
    assert 'nwr["shop"="beauty"]["beauty"~"nail"]["website"](area.city);' in queries[-1]


def test_osm_filters():
    assert osm_filters("Автомойка") == ['"amenity"="car_wash"']
    assert osm_filters("Салон красоты")[0] == '"shop"="beauty"'
    assert osm_filters("Маникюр")[0] == '"shop"="beauty"]["beauty"~"nail"'
    assert osm_filters("Наращивание ресниц")[0] == '"shop"="beauty"]["beauty"~"lash|brow"'
    assert osm_filters("Парикмахер") == ['"shop"="hairdresser"']
    assert osm_filters("Барбершоп")[0] == '"shop"="hairdresser"]["name"~"барбер|barber",i'
    assert osm_filters("Пекарня") == ['"name"~"пекар",i']

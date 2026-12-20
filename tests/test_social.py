"""Мастера без сайта: ссылки на профили, «как записываются», чтение шапки профиля."""

import pytest
from aiohttp.test_utils import TestServer

from settings import load_scoring
from site_check import SiteFetcher, make_session
from social import Booking, SocialProfile, detect_booking, parse_count, parse_social_url, social_links
from scoring import score_social
from tests.fakes import SocialSite, social_reader

CFG = load_scoring()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.instagram.com/nails_kazan/", ("instagram", "nails_kazan")),
        ("instagram.com/Nails.Kazan?igsh=abc123", ("instagram", "nails.kazan")),
        ("http://instagram.com/@lash.master", ("instagram", "lash.master")),
        ("https://instagram.com/p/C1x2y3z/", None),  # пост, а не профиль
        ("https://www.instagram.com/reel/abc/", None),
        ("https://www.instagram.com/", None),
        ("https://instagram.com.evil.ru/nails", None),
        ("https://notinstagram.com/nails", None),
        ("https://vk.com/lak_studio", ("vk", "lak_studio")),
        ("https://m.vk.com/club123", ("vk", "club123")),
        ("https://vk.com/away.php?to=https%3A%2F%2Fexample.ru", None),
        ("https://t.me/brovi_kzn", ("telegram", "brovi_kzn")),
        ("https://t.me/s/Brovi_Kzn", ("telegram", "brovi_kzn")),
        ("https://t.me/+AbCdEfGh", None),  # ссылка-приглашение
        ("https://t.me/joinchat/AbCdEf", None),
        ("https://example.ru/instagram", None),
        ("", None),
    ],
)
def test_parse_social_url(url, expected):
    assert parse_social_url(url) == expected


def test_social_links_order_and_duplicates():
    links = {
        "telegram": "https://t.me/brovi_kzn",
        "vk": "lak_studio",  # в OpenStreetMap часто пишут просто имя
        "instagram": "https://www.instagram.com/nails_kazan/",
        "whatsapp": "https://wa.me/79990001122",
    }
    assert social_links("https://instagram.com/Nails_Kazan", links) == [
        "https://www.instagram.com/nails_kazan/",
        "https://vk.com/lak_studio",
        "https://t.me/brovi_kzn",
    ]
    assert social_links("https://salon.ru/", {}) == []


@pytest.mark.parametrize(
    ("bio", "method"),
    [
        ("Маникюр. Запись в директ 💅", "direct"),
        ("Запись в Direct", "direct"),
        ("Пишите в ДИРЕКТ", "direct"),
        ("Директор салона — Анна", "unknown"),  # «директор» — не директ
        ("Запись в лс", "messages"),
        ("Запись: л/с или л.с.", "messages"),
        ("Записаться — в личку", "messages"),
        ("Пишите 👇", "messages"),
        ("Запись по WhatsApp +7 999 123-45-67", "whatsapp"),
        ("Запись в ватсап", "whatsapp"),
        ("Запись в тг @brovi", "telegram"),
        ("Запись по телефону 8 (999) 123-45-67", "phone"),
        ("Онлайн-запись по ссылке ниже", "online"),
        ("Директ или онлайн-запись по ссылке", "online"),  # есть онлайн-запись — она главнее
        ("Наращивание ресниц, Казань", "unknown"),
    ],
)
def test_detect_booking(bio, method):
    assert detect_booking(bio).method == method


def test_detect_booking_links_and_slots():
    booking = detect_booking("Свободные окошки на неделю — в сторис", ["https://taplink.cc/master"])
    assert booking.slots and booking.link_page and booking.method == "unknown"
    assert detect_booking("Ресницы", ["https://n123.yclients.com/company/1"]).method == "online"
    whatsapp = detect_booking("Пишите в директ", ["https://wa.me/79990001122"])
    assert whatsapp.method == "direct" and whatsapp.channels == ["direct", "whatsapp"]


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("1,234 Followers, 56 Following, 78 Posts", 1234),
        ("56 Following, 2 345 Followers", 2345),
        ("12,5 тыс. подписчиков", 12500),
        ("3 512 подписчиков", 3512),
        ("12K Followers", 12000),
        ("1.2M followers", 1200000),
        ("1 024 subscribers", 1024),
        ("@brovi_kzn", None),
    ],
)
def test_parse_count(text, count):
    assert parse_count(text) == count


def profile(**overrides) -> SocialProfile:
    data = dict(network="instagram", username="nails_kazan", url="https://www.instagram.com/nails_kazan/", ok=True,
                name="Маникюр Казань", bio="Запись в директ 💅", followers=2400, is_business=True)
    data.update(overrides)
    return SocialProfile(**data)


def test_master_writing_in_direct_is_hot():
    master = profile()
    result = score_social(master, detect_booking(master.bio), CFG, category="Маникюр")
    assert result.tier == "hot" and result.total >= 85, result.breakdown
    assert result.problems[:3] == [
        "нет своего сайта — только Instagram",
        "запись через директ — клиенты ждут ответа и уходят",
        "нет онлайн-записи",
    ]
    assert result.offers[0] == "Telegram-бот для записи"
    assert "Сайт-визитка с прайсом и записью" in result.offers
    assert result.site_score == 0 and set(result.breakdown) == set(CFG.max_points)


def test_master_with_online_booking_is_not_hot():
    master = profile(bio="Онлайн-запись по ссылке", links=["https://n123.yclients.com/"], followers=800, is_business=False)
    result = score_social(master, detect_booking(master.bio, master.links), CFG, category="Брови")
    assert result.tier != "hot", result.breakdown
    assert "Telegram-бот для записи" not in result.offers
    assert "нет онлайн-записи" not in result.problems


def test_unread_profile_is_warm_not_hot():
    closed = profile(ok=False, bio="", followers=None, is_business=False, error="Instagram не показывает профиль без входа")
    result = score_social(closed, Booking(), CFG, category="Маникюр")
    assert result.tier == "warm", result.breakdown
    assert "прочитать не удалось" in result.breakdown["data_confidence"]["reason"]
    assert result.problems == ["нет своего сайта — только Instagram"]  # чего не знаем — не пишем


@pytest.fixture
async def site():
    social = SocialSite()
    server = TestServer(social.app())
    await server.start_server()
    session = make_session(allow_private=True)
    social.server = server
    social.fetcher = SiteFetcher(session, allow_private=True)
    yield social
    await session.close()
    await server.close()


async def test_read_instagram(site):
    reader = social_reader(site.fetcher, site.server)
    master = await reader.read("https://instagram.com/Nails_Kazan?igsh=1")
    assert master.ok and master.error == ""
    assert master.key == "instagram.com/nails_kazan" and master.url == "https://www.instagram.com/nails_kazan/"
    assert master.name == "Маникюр Казань | Анна" and "Запись в директ" in master.bio
    assert (master.followers, master.category, master.is_business) == (2400, "Nail Salon", True)

    brows = await reader.read("https://www.instagram.com/online_brows/")
    assert brows.links == ["https://n123.yclients.com/company/1"] and brows.phone == "+79990001122"

    # API не ответил — читаем описание обычной страницы
    lena = await reader.read("https://www.instagram.com/html_only/")
    assert lena.ok and lena.name == "Лена Мастер"
    assert lena.bio == "Наращивание ресниц. Запись в лс" and lena.followers == 1234

    missing = await reader.read("https://www.instagram.com/nobody_here/")
    assert not missing.ok and missing.error == "профиль Instagram не найден"
    assert not reader.instagram_blocked

    # Вместо профиля — общая страница входа: шапки нет, Instagram на паузе
    wall = await reader.read("https://www.instagram.com/generic_wall/")
    assert not wall.ok and "без входа" in wall.error and wall.bio == ""
    assert reader.instagram_blocked


async def test_instagram_login_wall_pauses_instagram(site):
    reader = social_reader(site.fetcher, site.server)
    closed = await reader.read("https://www.instagram.com/closed_master/")
    assert not closed.ok and "без входа" in closed.error
    assert reader.instagram_blocked

    # Пока Instagram не пускает, бот его не дёргает
    asked = len(site.requests)
    again = await reader.read("https://www.instagram.com/nails_kazan/")
    assert not again.ok and "пробую снова позже" in again.error
    assert len(site.requests) == asked

    # VK и Telegram это не мешает
    assert (await reader.read("https://t.me/brovi_kzn")).ok


async def test_read_vk_and_telegram(site):
    reader = social_reader(site.fetcher, site.server)
    studio = await reader.read("https://vk.com/lak_studio")
    assert studio.ok and studio.name == "Студия маникюра «Лак»"
    assert "личные сообщения" in studio.bio and studio.followers == 3512 and studio.is_business
    assert detect_booking(studio.bio).method == "messages"

    closed = await reader.read("https://vk.com/closed")
    assert not closed.ok and "без входа" in closed.error
    assert not (await reader.read("https://vk.com/nobody_here")).ok

    brows = await reader.read("https://t.me/brovi_kzn")
    assert brows.ok and brows.name == "Брови Казань — Мария" and brows.followers == 1024
    assert "Пишите @maria_brows" in brows.bio.replace("\n", " ")
    assert brows.links == ["https://t.me/maria_brows"]
    assert detect_booking(brows.bio).method == "messages"

    nobody = await reader.read("https://t.me/nobody_here")
    assert not nobody.ok and nobody.error == "профиль Telegram не найден"

    wrong = await reader.read("https://example.ru/")
    assert not wrong.ok and "не профиль" in wrong.error


async def test_unreachable_network_is_an_error_not_a_crash():
    session = make_session(allow_private=True)
    try:
        reader = social_reader(SiteFetcher(session, allow_private=True, timeout=3), None,
                               instagram="http://127.0.0.1:9", vk="http://127.0.0.1:9", telegram="http://127.0.0.1:9")
        result = await reader.read("https://t.me/brovi_kzn")
    finally:
        await session.close()
    assert not result.ok and result.error.startswith("Telegram не открылся")

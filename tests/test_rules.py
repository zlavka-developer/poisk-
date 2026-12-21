"""Разбор сайта по правилам (без Claude): сферы, цены, адреса, что не так с содержанием и итоговая анкета."""

import pytest

from rules import (
    Rules,
    addresses_in,
    booking_method,
    business_scale,
    company_name,
    contact_person,
    content_problems,
    observe,
    old_dates,
    prices_in,
)
from scoring import score_lead
from settings import DEFAULT_CATEGORIES, load_scoring
from sources import Company
from spheres import OTHER, SPHERES, find_sphere, normalize
from tests.fakes import example_check, good_check

BY_KEY = {sphere.key: sphere for sphere in SPHERES}
FILLER = "Мы работаем для вас каждый день и всегда рады помочь. Опытные специалисты и гарантия на все работы.\n" * 20


# ---------------------------------------------------------------- сферы


def test_every_default_category_is_known():
    expected = {
        "Стоматология": "dentistry", "Автосервис": "auto", "Салон красоты": "beauty", "Фитнес-клуб": "fitness",
        "Кафе": "cafe", "Медцентр": "medical", "Автомойка": "carwash", "Юристы": "law", "Магазин": "shop",
        "Гостиница": "hotel", "Недвижимость": "realty", "Обучение": "education",
    }  # fmt: skip
    for category in DEFAULT_CATEGORIES:
        assert find_sphere((10, category)).key == expected.get(category, "beauty"), category


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("Ветеринарная клиника «Друг»: приём ветеринара, прививки", "vet"),
        ("Детская стоматология и ортодонтия", "dentistry"),
        ("Психолог онлайн", "consulting"),
        ("Йога и пилатес для начинающих", "fitness"),
        ("Хостел в центре", "hotel"),
        ("Натяжные потолки под ключ", "construction"),
        ("Клининг и уборка квартир", "household"),
        ("Грузоперевозки и эвакуатор", "transport"),
        ("Фотограф на свадьбу", "events"),
        ("Горящие туры и экскурсии", "tourism"),
        ("Запчасти для иномарок", "shop"),
        ("Обработка металла лазером", "other"),
        ("", "other"),
    ],
)
def test_sphere_by_text(text, key):
    assert find_sphere((1, text)).key == key


def test_category_is_stronger_than_site_text():
    # На сайте кафе много слов про товары и доставку, но искали мы кафе
    text = "Магазин подарков, товары, корзина, букет, каталог товаров"
    assert find_sphere((10, "Кафе"), (0.5, text)).key == "cafe"


def test_spheres_are_filled_in():
    assert len({sphere.key for sphere in SPHERES}) == len(SPHERES)
    for sphere in (*SPHERES, OTHER):
        assert "ё" not in sphere.stems + "".join(stems for stems, _ in sphere.services)  # в тексте «ё» уже нет
        assert len(sphere.ideas) >= 2 and sphere.benefit and len(sphere.clients) == 2
        assert not sphere.benefit.endswith(".") and sphere.benefit[0].islower()  # продолжает фразу письма
        assert sphere.booking in ("", "запись", "бронирование")


def test_sphere_when_online_booking_exists():
    ready = BY_KEY["dentistry"].with_booking()
    assert ready.ideas == ("напоминания о визите", "ответы о ценах и графике", "сбор отзывов")
    assert ready.benefit.startswith("пациент получает в Telegram напоминание о записи")
    assert "напоминание о брони" in BY_KEY["hotel"].with_booking().benefit


# ---------------------------------------------------------------- что видно в тексте


def test_prices():
    text = normalize("Маникюр от 1\u00a0500 руб., стрижка 3000 ₽, окрашивание 25 000 р., брови 700р. Мы работаем 10 лет")
    assert prices_in(text) == [1500, 3000, 25000, 700]
    assert prices_in(normalize("Стрижка 5 000 ₸, бороды — 45 BYN")) == [5000, 45]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Казань, ул. Баумана, 15", {"баумана 15"}),
        ("улица Баумана, д. 15 и ул.Баумана 15", {"баумана 15"}),
        ("Невский проспект, 10", {"невский 10"}),
        ("ул. 8 Марта, 3; ул. 1-я Советская, 5", {"8 марта 3", "1-я советская 5"}),
        ("УЛ. БАУМАНА, 15", {"баумана 15"}),
        ("площадь помещения 50 м2, площадь 45 кв. м 3 комнаты", set()),
    ],
)
def test_addresses(text, found):
    assert addresses_in(text) == found


@pytest.mark.parametrize(
    ("text", "scale"),
    [
        ("Казань, ул. Баумана, 15", "small"),
        ("ул. Баумана, 15\nул. Пушкина, 2\nпр. Победы, 100", "medium"),
        ("Наши клиники работают без выходных", "medium"),
        ("Более 120 магазинов по всей России", "large"),
        ("Мы работаем с 2015 года", "unknown"),
    ],
)
def test_business_scale(text, scale):
    assert business_scale(text, normalize(text)) == scale


@pytest.mark.parametrize(
    ("lines", "result"),
    [
        (["Акция! Скидка 20% до 31 декабря 2021 года"], "остались акции 2021 года"),
        (["Цены действительны на 2022 год"], "остались цены 2022 года"),
        (["Новости 2019", "Новости 2025"], ""),  # есть и свежие
        (["Акция до 31.12.2025"], ""),  # прошлый год — ещё не запустение
        (["Работаем с 2005 года, скидки"], ""),
        (["Лицензия от 12.03.2015, цены"], ""),
        (["© 2018 Акции и скидки"], ""),
        (["Акции и скидки"], ""),
    ],
)
def test_old_dates(lines, result):
    assert old_dates(lines, this_year=2026) == result


@pytest.mark.parametrize(
    ("lines", "name"),
    [
        (["Директор", "Иванов Пётр Сергеевич"], "Пётр Сергеевич"),
        (["Главный врач: Смирнова Ольга Викторовна"], "Ольга Викторовна"),
        (["ИП Петрова Анна Ивановна, ОГРНИП 304"], "Анна Ивановна"),
        (["Врачи", "Иванов Пётр Сергеевич", "Сидорова Мария Олеговна"], ""),  # кто из них главный, неизвестно
        (["Разработка сайта — ИП Козлов Иван Петрович"], ""),  # это веб-студия
        (["Руководитель", "Наша команда"], ""),
    ],
)
def test_contact_person(lines, name):
    assert contact_person(lines) == name


@pytest.mark.parametrize(
    ("title", "text", "name"),
    [
        ("Стоматология «Пример» — лечение зубов", "", "Стоматология «Пример»"),
        ("Стоматология в Казани — клиника «Улыбка»", "", "Улыбка"),
        ("Лечение зубов в Казани недорого | Дента Люкс", "", "Дента Люкс"),
        ("Главная", "© 2019–2024 ООО «Дента Плюс». Все права защищены", "ООО «Дента Плюс»"),
        ("", "", ""),
    ],
)
def test_company_name(title, text, name):
    assert company_name(example_check(title=title, text=text), BY_KEY["dentistry"]) == name


# ---------------------------------------------------------------- выводы о сайте


def test_booking_method():
    dent, shop = BY_KEY["dentistry"], BY_KEY["shop"]
    assert booking_method(good_check(), dent, "") == "online"
    assert booking_method(example_check(), dent, "") == "phone_only"
    assert booking_method(example_check(forms=1), dent, "") == "form"
    assert booking_method(example_check(messengers={"whatsapp": "https://wa.me/7"}), dent, "") == "messenger"
    assert booking_method(example_check(phones=[]), dent, "") == "unknown"  # осталась только почта
    assert booking_method(example_check(phones=[], emails=[]), dent, "") == "none"
    cart = normalize("Добавить в корзину")
    assert booking_method(example_check(), shop, cart) == "online"
    assert booking_method(example_check(), dent, cart) == "phone_only"  # корзина — ещё не запись к врачу


def test_missing_content_only_when_everything_was_read():
    dent = BY_KEY["dentistry"]

    def problems(text, **overrides):
        return content_problems(example_check(text=text, **overrides), dent, normalize(text), old="")

    assert problems(FILLER) == ["не видно цен", "не видно отзывов", "не указаны часы работы"]
    assert problems(FILLER + "Прайс-лист. Отзывы. Ежедневно с 9 до 21. Наш адрес") == []
    assert problems(FILLER, text_cut=True) == []  # страницу прочитали не до конца
    assert problems("Лечение зубов") == []  # текста мало: выводы делать не из чего

    # Юристы цен на сайте обычно не пишут, запись и часы работы для них не так важны
    law = content_problems(example_check(text=FILLER), BY_KEY["law"], normalize(FILLER), old="остались акции 2021 года")
    assert law == ["остались акции 2021 года", "не видно отзывов"]


def test_observe_bad_site():
    company = Company("Стоматология «Пример»", "http://example-dent.ru", "Стоматология", "Казань", "2gis")
    text = (
        "Стоматология «Пример»\nЛечение кариеса, имплантация, протезирование\nЛечение кариеса — от 3000 ₽\n"
        "Казань, ул. Пушкина, 1\nРежим работы: ежедневно с 9 до 21\nДиректор: Иванов Пётр Сергеевич\n" + FILLER
    )
    obs = observe(company, example_check(text=text, copyright_year=2018), this_year=2026)
    assert obs.industry == "Стоматология" and obs.booking_method == "phone_only" and obs.booking_relevant
    assert obs.services == ["лечение кариеса", "имплантация", "протезирование"]
    assert obs.has_prices and not obs.has_clear_cta and obs.repetitive_requests and obs.site_outdated
    assert obs.business_scale == "small" and obs.commercial_potential == "medium"
    assert obs.contact_person == "Пётр Сергеевич" and obs.confidence == "medium"
    assert obs.problems == ["не видно отзывов"]
    assert obs.offers[0] == "Telegram-бот: запись к врачу, напоминания о визите" and len(obs.offers) == 3
    assert obs.summary == (
        "На сайте: лечение кариеса, имплантация, протезирование. Обратиться можно только по телефону."
    )


def test_observe_site_with_booking():
    check = good_check()
    check.text = "Лечение кариеса\n" + FILLER
    company = Company("Клиника «Улыбка»", "https://smile.ru", "Стоматология", "Казань", "2gis")
    obs = observe(company, check, this_year=2026)
    assert obs.booking_method == "online" and not obs.repetitive_requests
    assert obs.automation_ideas == []  # бот у клиники уже есть
    assert obs.summary.endswith("Есть онлайн-запись.")

    check.telegram_bot = ""
    obs = observe(company, check, this_year=2026)
    assert obs.automation_ideas == ["напоминания о визите", "ответы о ценах и графике", "сбор отзывов"]


def test_observe_unknown_business_is_careful():
    company = Company("", "https://metal.ru", "", "", "manual")
    obs = observe(company, example_check(title="Лазерная резка", text="Режем металл лазером\n" + FILLER), this_year=2026)
    assert obs.industry == "" and obs.company_name == "Лазерная резка"
    assert not obs.booking_relevant and not obs.repetitive_requests
    assert obs.confidence == "low"


async def test_rules_scores():
    """Плохой сайт остаётся горячим, хороший — холодным и без Claude."""
    rules = Rules()
    assert rules.name == ""  # «⏳ … пишет» показывать незачем
    company = Company("Стоматология «Пример»", "http://example-dent.ru", "Стоматология", "Казань", "2gis")
    scores = []
    for check in (example_check(text=FILLER, copyright_year=2018), good_check()):
        observations = await rules.analyze_site(company, check)
        result = score_lead(check, observations, load_scoring(), category="Стоматология", this_year=2026)
        scores.append((result.tier, result.total))
    assert scores[0][0] == "hot" and scores[1][0] == "cold", scores
    await rules.close()

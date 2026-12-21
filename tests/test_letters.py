"""Черновики и коммерческое предложение по шаблонам: смысл, подпись и опрятность текста для всех сфер."""

import re

import pytest

from letters import APPROACHES, NO_CONTACTS, NO_NAME, booking_line, outreach_drafts, parse_author, phrases_for, proposal
from settings import load_settings
from spheres import OTHER, SPHERES, find_sphere

ME = "Меня зовут Иван, делаю сайты и ботов. Telegram @ivan_dev, +7 999 123-45-67"
ALL_PROBLEMS = [
    "нет meta viewport",
    "нет призывов к действию и форм",
    "онлайн-запись не обнаружена",
    "сайт работает без HTTPS",
    "главная грузится 5.4 с",
    "на сайте не нашлось телефона и почты",
    "© 2018 — сайт давно не обновляли",
    "остались акции 2021 года",
    "не видно цен",
    "не видно отзывов",
    "не указаны часы работы",
    "не видно адреса",
    "нет ссылок на мессенджеры",
    "нет title или description для поиска",
    "не подключена аналитика",
    "нет robots.txt",
]
OTHER_PROBLEMS = [
    "сайт не подстраивается под ширину телефона",
    "нет формы заявки",
    "нет призывов к действию",
    "ошибка SSL-сертификата",
    "запись только по телефону",
    "Тексты длинные и сухие",  # такое когда-то мог найти Claude
]
METHODS = ("online", "form", "messenger", "phone_only", "none", "unknown")
SOCIAL_METHODS = ("direct", "messages", "whatsapp", "telegram", "phone", "unknown", "online")


def site(name="Стоматология «Пример»", category="Стоматология", problems=(), method="phone_only", **check) -> dict:
    return {
        "kind": "site",
        "name": name,
        "category": category,
        "url": "https://www.example-dent.ru/",
        "problems": list(problems),
        "observations": {"industry": category, "services": [], "booking_method": method},
        "check": check,
        "drafts": [],
    }


def master(name="Ногти у Анны", category="Маникюр", bio="", method="direct", network="instagram", ok=True, slots=False) -> dict:
    return {
        "kind": "social",
        "name": name,
        "category": category,
        "url": "https://www.instagram.com/nails_kazan/",
        "problems": ["нет своего сайта — только Instagram"],
        "observations": {"industry": category},
        "profile": {"network": network, "bio": bio, "ok": ok, "category": ""},
        "booking": {"method": method, "slots": slots},
        "check": {},
        "drafts": [],
    }


def rounds(lead: dict, count: int, about: str = ME) -> list[list[str]]:
    """Тексты, которые увидит человек, если нажимать «🔄 Другие варианты»."""
    lead, result = dict(lead), []
    for _ in range(count):
        drafts = outreach_drafts(lead, about)
        assert [draft.approach for draft in drafts] == list(APPROACHES)
        lead["drafts"] = [draft.model_dump() for draft in drafts]
        result.append([draft.text for draft in drafts])
    return result


# ---------------------------------------------------------------- подпись


@pytest.mark.parametrize(
    ("about", "name", "contacts"),
    [
        (ME, "Иван", ["@ivan_dev", "+7 999 123-45-67"]),
        ("Я Анна, делаю сайты. Пиши: anna@example.ru", "Анна", ["anna@example.ru"]),
        ("Анна-Мария. https://t.me/anna_dev, портфолио anna.dev/works", "Анна-Мария", ["https://t.me/anna_dev", "anna.dev/works"]),
        ("меня зовут Олег", "Олег", []),
        ("меня зовут маша делаю сайты телеграм @masha_dev", "Маша", ["@masha_dev"]),
        ("меня зовут анна-мария", "Анна-Мария", []),
        ("Имя: Света\nСайт света.рф", "Света", ["света.рф"]),
        ("Я веб-разработчик из Казани", "", []),
        ("Я Веб-разработчик. Боты для бизнеса", "", []),
        ("Сайты и боты под ключ", "", []),
        ("", "", []),
    ],
)
def test_parse_author(about, name, contacts):
    author = parse_author(about)
    assert (author.name, author.contacts) == (name, contacts)


def test_default_about_me_has_no_name():
    author = parse_author(load_settings().about_me)
    assert author.signature == NO_NAME and author.intro == "Делаю сайты и Telegram-ботов для малого бизнеса."


# ---------------------------------------------------------------- смысл


def test_site_letters_name_the_problem():
    texts = rounds(site(problems=ALL_PROBLEMS[:3]), 3)
    problem = "\n".join(variant[0] for variant in texts)
    assert "example-dent.ru" in problem and "www." not in problem
    assert "мелко" in problem and "нет ни кнопки, ни формы" in problem and "нет онлайн-записи" in problem
    assert "пациенты выбирают тех, к кому можно записаться сразу" in problem
    benefit = "\n".join(variant[1] for variant in texts)
    assert "вашей стоматологии" in benefit and "пациент сам выбирает врача и время" in benefit
    assert all(text.endswith("Иван\n@ivan_dev, +7 999 123-45-67") for variant in texts for text in variant[:2])
    assert all(text.endswith("\nИван") for text in (variant[2] for variant in texts))


def test_wording_depends_on_how_the_site_takes_requests():
    dent, hotel, shop = (find_sphere((1, text)) for text in ("стоматология", "гостиница", "магазин"))
    no_booking = ["онлайн-запись не обнаружена"]
    assert phrases_for(no_booking, dent, "phone_only")[0].there == "нет онлайн-записи"
    assert phrases_for(no_booking, dent, "form")[0].there == "нельзя сразу записаться, можно только оставить заявку"
    assert phrases_for(no_booking, hotel, "phone_only")[0].there == "нет онлайн-бронирования"
    assert phrases_for(no_booking, hotel, "form")[0].fix == "подключить онлайн-бронирование"
    # В магазине с корзиной форма заявки не нужна
    assert phrases_for(["нет формы заявки"], shop, "online") == []
    assert phrases_for(["нет формы заявки"], shop, "phone_only")[0].there == "нет формы, чтобы оставить заявку"


def test_phrases_are_not_repeated_and_unknown_problem_is_kept():
    dent = find_sphere((1, "стоматология"))
    phrases = phrases_for(["нет title или description для поиска", "нет robots.txt", "Тексты длинные и сухие"], dent)
    assert [phrase.step for phrase in phrases] == ["Настройка для поиска", "Исправить: Тексты длинные и сухие"]
    assert phrases[1].after_link == phrases[1].fact == "тексты длинные и сухие"
    assert phrases_for(["SEO не настроено"], dent)[0].fact == "SEO не настроено"
    assert phrases_for(["главная грузится 5.4 с"], dent)[0].whole == "главная страница открывается дольше 5 секунд"
    assert phrases_for(["© 2018 — сайт давно не обновляли"], dent)[0].whole.endswith("стоит 2018 год")


def test_minor_problems_do_not_start_the_letter():
    texts = rounds(site(problems=["не подключена аналитика", "не видно цен"]), 3)
    assert all("счётчик" not in text and "Метрик" not in text for variant in texts for text in variant)


def test_site_without_problems_is_not_blamed():
    lead = site(name="Клиника «Улыбка»", method="online", booking=["YCLIENTS"], telegram_bot="https://t.me/smile_bot")
    texts = [text for variant in rounds(lead, 3) for text in variant]
    assert all("теряются" not in text and "поправить" not in text for text in texts)
    assert any("сделан аккуратно" in text for text in texts)
    assert "доработка сайта" in proposal(lead, ME)


def test_existing_bot_and_booking_are_respected():
    # Бот уже есть — предлагаем доработку сайта, а не второго бота
    with_bot = site(problems=ALL_PROBLEMS[:2], telegram_bot="https://t.me/dent_bot")
    benefit = [variant[1] for variant in rounds(with_bot, 2)]
    assert all("возьмёт на себя" not in text and "example-dent.ru" in text for text in benefit)
    assert "Telegram-бот." not in proposal(with_bot, ME)

    # Онлайн-запись уже есть — боту остаются напоминания, вопросы и отзывы
    with_booking = site(problems=["не видно цен"], method="online", booking=["DIKIDI"])
    text = "\n".join(variant[1] for variant in rounds(with_booking, 3)) + proposal(with_booking, ME)
    assert "пациент получает в Telegram напоминание о записи" in text and "запись к врачу" not in text

    salon = site(category="Салон красоты", problems=["не видно цен"], method="online", booking=["YCLIENTS"])
    text = "\n".join(variant[1] for variant in rounds(salon, 3)) + proposal(salon, ME)
    assert "напоминания о визите и ответы о ценах" in text and "свободных окошек" not in text


def test_master_letters_quote_the_profile():
    bio = "Маникюр • педикюр • гель-лак\nЗапись в директ 💅\nСвободные окошки — в сторис"
    texts = rounds(master(bio=bio, slots=True), 3)
    assert any("Вижу в профиле: «Запись в директ 💅»" in variant[0] for variant in texts)
    assert all("Свободные окошки бот покажет сам" in variant[0] for variant in texts)
    offer = proposal(master(bio=bio, slots=True), ME)
    assert "Запись у вас через директ." in offer and "Свободные окошки приходится публиковать вручную" in offer


@pytest.mark.parametrize(
    ("bio", "method", "line"),
    [
        ("Маникюр • Запись в директ 💅", "direct", "Запись в директ 💅"),
        ("Массаж. Пишите в личные сообщения группы. Казань", "messages", "Пишите в личные сообщения группы"),
        ("Стрижки. Звоните: +7 999 123-45-67", "phone", ""),  # свой номер мастеру не цитируем
        ("Маникюр", "direct", ""),
        ("Запись в директ", "unknown", ""),
    ],
)
def test_booking_line(bio, method, line):
    assert booking_line(bio, method) == line


def test_closed_profile_is_not_described():
    lead = master(ok=False, method="unknown")
    text = "\n".join(text for variant in rounds(lead, 3) for text in variant) + proposal(lead, ME)
    assert "Вижу" not in text and "Из профиля" not in text and "Запись у вас" not in text


def test_master_with_online_booking_gets_another_offer():
    text = "\n".join(text for variant in rounds(master(method="online"), 2) for text in variant)
    assert "онлайн-запись у вас уже есть" in text and "своего сайта, похоже, нет" in text


def test_company_without_site_is_not_a_master():
    lead = master(name="Кофейня «Зерно»", category="Кафе", method="messages", network="vk")
    text = "\n".join(text for variant in rounds(lead, 2) for text in variant) + proposal(lead, ME)
    assert "вашего заведения" in text and "во ВКонтакте" in text and "гость бронирует столик" in text
    assert "мастер" not in text and "примерами работ" not in text


def test_placeholders_when_nothing_is_known_about_author():
    lead = site(problems=ALL_PROBLEMS[:3])
    assert all(NO_NAME in text for text in rounds(lead, 1, about="")[0])
    offer = proposal(lead, "")
    assert offer.endswith(f"{NO_NAME}\n{NO_CONTACTS}") and "[стоимость]" in offer


def test_cyrillic_domain_is_readable():
    lead = site(problems=ALL_PROBLEMS[:1])
    lead["url"] = "https://xn--80aswg.xn--p1ai/contacts"
    assert any("сайт.рф" in text for text in rounds(lead, 1)[0])


# ---------------------------------------------------------------- «🔄 Другие варианты»


@pytest.mark.parametrize(
    "lead",
    [
        site(problems=ALL_PROBLEMS[:3]),
        site(problems=["не видно цен"]),
        site(),
        site(telegram_bot="https://t.me/x_bot"),
        master(),
        master(method="online"),
        master(category="Кафе"),
    ],
)
def test_other_variants_are_different(lead):
    texts = rounds(lead, 7)
    for number in range(3):
        column = [variant[number] for variant in texts]
        assert all(now != after for now, after in zip(column, column[1:], strict=False))
        assert column[0] in column[1:]  # варианты идут по кругу, а не кончаются


def test_different_companies_get_different_letters():
    first = {rounds(site(name=f"Клиника {number}", problems=ALL_PROBLEMS[:3]), 1)[0][0] for number in range(12)}
    assert len(first) > 1


def test_drafts_from_claude_do_not_break_templates():
    lead = site(problems=ALL_PROBLEMS[:3])
    lead["drafts"] = [{"approach": "Через проблему", "text": "Письмо, которое раньше написал Claude"}]
    assert outreach_drafts(lead, ME)[0].text == rounds(site(problems=ALL_PROBLEMS[:3]), 1)[0][0]


# ---------------------------------------------------------------- опрятность всех текстов сразу

# Пол пишущего бот не знает: «посмотрел», «готова» и т. п. в письмах быть не должно
GENDERED_RE = re.compile(
    r"\b(?:посмотрел|увидел|заметил|наш[её]л|нашла|изучил|открыл|зашел|зашла|решил|сделал|работал|готов|рад|уверен|должен)а?\b"
)
# …а это не про автора письма
NOT_AUTHOR_RE = re.compile(r"звонить готов не каждый|тому, кто готов обратиться|машина готова")


def check_text(text: str, limit: int) -> None:
    assert 60 < len(text) <= limit, (len(text), text)
    assert not re.search(r"[{}*#_`<>]|None", text.replace("@ivan_dev", "")), text
    assert "  " not in text and " ," not in text and " ." not in text and ".." not in text, text
    assert not GENDERED_RE.search(NOT_AUTHOR_RE.sub("", text.lower())), text
    assert not re.search(r"\n{3,}|\n | \n", text), text
    for sentence in re.split(r"(?<=[.?!])\s+", text):
        assert sentence.count(":") <= 1 or "\n" in sentence, sentence  # два двоеточия в одной фразе — нечитаемо


def all_leads():
    categories = [sphere.title for sphere in SPHERES] + [OTHER.title]
    for number, category in enumerate(categories):
        for shift in range(0, len(ALL_PROBLEMS), 3):
            yield site(category=category, problems=ALL_PROBLEMS[shift : shift + 4], method=METHODS[(number + shift) % 6])
        for problem in OTHER_PROBLEMS:
            yield site(category=category, problems=[problem], method=METHODS[number % 6])
        yield site(category=category)
        yield site(category=category, problems=ALL_PROBLEMS, booking=["YCLIENTS"], method="online")
        yield site(category=category, problems=ALL_PROBLEMS[2:], telegram_bot="https://t.me/x_bot")
        for method in SOCIAL_METHODS:
            network = ("instagram", "vk", "telegram")[number % 3]
            yield master(category=category, method=method, network=network, bio="Запись в директ, WhatsApp или лс", slots=True)
        yield master(category=category, ok=False, method="unknown")


def test_every_text_is_tidy():
    count = 0
    for lead in all_leads():
        for problem_text, benefit_text, short_text in rounds(lead, 3):
            for text in (problem_text, benefit_text):
                check_text(text, 900)
                assert text.startswith(("Здравствуйте!", "Добрый день!")), text
            check_text(short_text, 350)
            count += 3
        check_text(proposal(lead, ME), 2500)
    assert count > 1000

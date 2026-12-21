"""Отклики и коммерческое предложение по шаблонам — для работы без Claude.

Как написаны шаблоны:
- это черновики: бот ничего не отправляет, проверяет и отправляет человек;
- в тексте только то, что бот увидел на сайте или в профиле, без выдуманных цифр и примеров;
- пишет человек, пол которого бот не знает: «пишу», «вижу», а не «посмотрел»;
- без Markdown: текст копируют в мессенджер.

У каждого подхода несколько шаблонов. «🔄 Другие варианты» берёт следующий по кругу.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from analysis import OutreachDraft
from site_check import EMAIL_RE, PHONE_RE
from social import CHANNEL_PATTERNS, WRITE_RE
from spheres import Sphere, find_sphere, normalize

NO_NAME = "[Имя]"
NO_CONTACTS = "[телефон или Telegram]"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _join(items: list[str] | tuple[str, ...]) -> str:
    """«запись, напоминания и ответы»."""
    return ", ".join(items[:-1]) + " и " + items[-1] if len(items) > 1 else "".join(items)


def _paragraphs(*parts: str) -> str:
    """Собирает письмо из абзацев. Пустые вставки (нет «окошек», нет второй проблемы) следов не оставляют."""
    return "\n\n".join(re.sub(r" {2,}", " ", part).strip() for part in parts if part.strip())


# ---------------------------------------------------------------- подпись


@dataclass
class Author:
    """Кто пишет: имя и контакты из текста «О себе» (/about или about_me в settings.yaml)."""

    name: str = ""
    contacts: list[str] = field(default_factory=list)

    @property
    def intro(self) -> str:
        who = f"Меня зовут {self.name}, я делаю" if self.name else "Делаю"
        return f"{who} сайты и Telegram-ботов для малого бизнеса."

    @property
    def signature(self) -> str:
        return "\n".join([self.name or NO_NAME] + ([", ".join(self.contacts)] if self.contacts else []))


_NAME = r"([А-ЯЁA-Z][а-яёa-z]+(?:-[А-ЯЁA-Z][а-яёa-z]+)?)"
_NAMED = r"(?i:меня\s+зовут|мо[её]\s+имя|имя)\s*[:,—–-]?\s*"
_NAME_RES = (
    re.compile(rf"{_NAMED}{_NAME}"),
    re.compile(rf"(?:^|[.!\n]\s*)Я\s*[,—–-]?\s+{_NAME}"),
    re.compile(rf"^\s*{_NAME}\s*(?:[,.—–\n-]|$)"),
    re.compile(rf"{_NAMED}([а-яёa-z]{{2,}}(?:-[а-яёa-z]+)?)"),  # с телефона часто пишут «меня зовут маша»
)
# «Я Веб-разработчик», «Сайты, боты» — это не имена
_NOT_NAME_RE = re.compile(r"^(?:веб|разраб|програм|дизайн|фриланс|мастер|специал|сайт|бот|привет|здравств|добр|дела|созда|telegram)")
_TELEGRAM_RE = re.compile(r"(?<![\w.@/])@[A-Za-z]\w{3,}|(?:https?://)?t\.me/\w{4,}")
_LINK_RE = re.compile(r"(?<![\w@.])(?:https?://)?(?:[\w-]+\.)+(?:ru|com|рф|by|kz|net|org|pro|dev|io|me|site|online|studio)\b(?:/[^\s,;]*)?", re.I)


def parse_author(about_me: str) -> Author:
    text = about_me.strip()
    author = Author()
    for regex in _NAME_RES:
        match = regex.search(text)
        if match and not _NOT_NAME_RE.search(match.group(1).lower()):
            author.name = "-".join(_capital(part) for part in match.group(1).split("-"))
            break
    rest = text
    for regex in (_TELEGRAM_RE, EMAIL_RE, PHONE_RE, _LINK_RE):
        for match in regex.finditer(rest):
            contact = match.group(0).strip().rstrip("./")
            if contact not in author.contacts and len(author.contacts) < 4:
                author.contacts.append(contact)
        rest = regex.sub(" ", rest)
    return author


# ---------------------------------------------------------------- проблемы человеческими словами


@dataclass(frozen=True)
class Phrase:
    """Проблема из карточки словами, понятными владельцу бизнеса."""

    there: str  # «нет онлайн-записи» — продолжение для «на сайте…»; если так не сказать, целиком в whole
    harm: str  # чем это мешает
    fix: str  # «подключить онлайн-запись»
    step: str  # пункт предложения
    gain: str  # что это даст
    whole: str = ""  # «браузер предупреждает…» — когда «на сайте…» не подходит
    minor: bool = False  # мелочь: с неё письмо не начинаем

    @property
    def fact(self) -> str:
        return self.whole or f"на сайте {self.there}"

    @property
    def after_link(self) -> str:
        """После адреса сайта: «Пишу по поводу сайта example.ru: там нет онлайн-записи»."""
        return self.whole or f"там {self.there}"


# Начало проблемы → фраза. В квадратных скобках — как на сайте обращаются (booking_method):
# «нет формы заявки [online]» — это магазин с корзиной, форма ему ни к чему, поэтому None
_PHRASES: tuple[tuple[str, Phrase | None], ...] = (
    (
        r"viewport|не подстраивается",
        Phrase(
            there="",
            whole="с телефона страницы открываются мелко, текст приходится увеличивать, а в ссылки трудно попасть пальцем",
            harm="Многие ищут как раз с телефона и такой сайт просто закрывают.",
            fix="сделать удобную версию для телефона",
            step="Удобная версия для телефона",
            gain="Текст читается без увеличения, а позвонить или написать можно в одно нажатие.",
        ),
    ),
    (
        r"призывов к действию и форм",
        Phrase(
            there="нет ни кнопки, ни формы для заявки",
            harm="Звонить готов не каждый, особенно вечером, и часть людей просто уходит.",
            fix="добавить заметную кнопку и короткую форму заявки",
            step="Кнопка и форма заявки",
            gain="Человек оставляет имя и телефон за полминуты, а вам сразу приходит сообщение.",
        ),
    ),
    (r"нет формы.*\[online\]", None),
    (
        r"нет формы",
        Phrase(
            there="нет формы, чтобы оставить заявку",
            harm="Оставить номер проще, чем звонить, и без формы часть людей просто уходит.",
            fix="добавить короткую форму заявки",
            step="Форма заявки",
            gain="Человек оставляет имя и телефон за полминуты, а вам сразу приходит сообщение.",
        ),
    ),
    (
        r"призывов к действию",
        Phrase(
            there="не сразу понятно, где оставить заявку",
            harm="Человек полистает страницу и уйдёт, так и не написав.",
            fix="добавить заметную кнопку для заявки",
            step="Заметная кнопка на каждом экране",
            gain="Посетитель сразу понимает, что делать дальше.",
        ),
    ),
    (
        r"онлайн-запис.*\[form\]",
        Phrase(
            there="нельзя сразу {to_book}, можно только оставить заявку",
            harm="Пока на неё ответят, {clients} успевают {to_book} в другом месте.",
            fix="подключить онлайн-{booking}",
            step="Онлайн-{booking}",
            gain="{Clients} {book} сами, даже ночью и в выходные.",
        ),
    ),
    (
        r"онлайн-запис|только по телефону",
        Phrase(
            there="нет онлайн-{booking_genitive}",
            harm="Когда телефон занят или уже не отвечает, {clients} выбирают тех, {where_to_book} сразу.",
            fix="подключить онлайн-{booking}",
            step="Онлайн-{booking}",
            gain="{Clients} {book} сами, даже ночью и в выходные.",
        ),
    ),
    (
        r"без https",
        Phrase(
            there="",
            whole="браузер предупреждает, что соединение с сайтом не защищено",
            harm="После такого предупреждения не каждый оставит свой телефон.",
            fix="включить защищённое соединение",
            step="Защищённое соединение (HTTPS)",
            gain="Браузер больше не пугает посетителей предупреждением.",
        ),
    ),
    (
        r"ssl",
        Phrase(
            there="",
            whole="браузер показывает ошибку сертификата вместо сайта",
            harm="После такого экрана многие дальше уже не идут.",
            fix="исправить сертификат",
            step="Рабочий сертификат безопасности",
            gain="Сайт открывается сразу, без предупреждений.",
        ),
    ),
    (
        r"грузится (?P<seconds>\d+)",
        Phrase(
            there="",
            whole="главная страница открывается дольше {seconds} секунд",
            harm="Столько ждут не все, особенно с телефона.",
            fix="ускорить загрузку",
            step="Быстрая загрузка",
            gain="Меньше людей уходит, не дождавшись страницы.",
        ),
    ),
    (
        r"телефона и почты",
        Phrase(
            there="не видно ни телефона, ни почты",
            harm="Даже тому, кто готов обратиться, непонятно, куда писать.",
            fix="вынести контакты на видное место",
            step="Контакты на видном месте",
            gain="Позвонить или написать можно с любой страницы.",
        ),
    ),
    (
        r"© (?P<year>\d{4})",
        Phrase(
            there="",
            whole="внизу сайта до сих пор стоит {year} год",
            harm="Посетитель может решить, что сайт заброшен.",
            fix="обновить вид и содержание",
            step="Свежий вид и актуальная информация",
            gain="Сразу видно, что компания работает и за сайтом следят.",
        ),
    ),
    (
        r"остались (?P<old>акции|цены|новости) (?P<year>\d{4})",
        Phrase(
            there="остались {old} {year} года",
            harm="Из-за этого кажется, что сайт заброшен.",
            fix="обновить вид и содержание",
            step="Свежий вид и актуальная информация",
            gain="Сразу видно, что компания работает и за сайтом следят.",
        ),
    ),
    (
        r"не видно цен|нет цен",
        Phrase(
            there="не видно цен",
            harm="Людям проще выбрать тех, у кого стоимость понятна сразу.",
            fix="добавить понятные цены",
            step="Цены на сайте",
            gain="Меньше вопросов «сколько стоит», обращаются те, кому цена подходит.",
        ),
    ),
    (
        r"отзыв",
        Phrase(
            there="не видно отзывов",
            harm="Новому человеку важно увидеть чужой опыт, прежде чем обратиться.",
            fix="добавить отзывы",
            step="Отзывы",
            gain="Новому человеку проще решиться.",
        ),
    ),
    (
        r"часы работы|режим работы",
        Phrase(
            there="не указаны часы работы",
            harm="Непонятно, когда можно приехать или позвонить.",
            fix="указать часы работы",
            step="Часы работы на видном месте",
            gain="Меньше лишних звонков и напрасных поездок.",
        ),
    ),
    (
        r"адрес",
        Phrase(
            there="не видно адреса",
            harm="Непонятно, как до вас добраться.",
            fix="добавить адрес и карту",
            step="Адрес и карта",
            gain="Маршрут строится в одно нажатие.",
        ),
    ),
    (
        r"мессенджер",
        Phrase(
            there="нет ссылки на Telegram или WhatsApp",
            harm="Многим проще написать, чем позвонить.",
            fix="добавить кнопки для связи в мессенджерах",
            step="Кнопки мессенджеров",
            gain="Написать вам можно в одно нажатие.",
            minor=True,
        ),
    ),
    (
        r"title|description|robots",
        Phrase(
            there="",
            whole="у сайта не заполнено описание для поиска",
            harm="Из-за этого в Яндексе и Google он выглядит невзрачно.",
            fix="настроить описание для поиска",
            step="Настройка для поиска",
            gain="В Яндексе и Google видно понятное название и описание.",
            minor=True,
        ),
    ),
    (
        r"аналитик",
        Phrase(
            there="нет счётчика посещений",
            harm="Без него непонятно, откуда приходят {clients}.",
            fix="подключить Яндекс Метрику",
            step="Счётчик посещений",
            gain="Видно, откуда приходят люди и на каком шаге уходят.",
            minor=True,
        ),
    ),
)


def _fill(phrase: Phrase, values: dict[str, str]) -> Phrase:
    return Phrase(
        minor=phrase.minor,
        **{
            name: getattr(phrase, name).format(**values)
            for name in ("there", "whole", "harm", "fix", "step", "gain")
        },
    )


def phrases_for(problems: list[str], sphere: Sphere, booking_method: str = "") -> list[Phrase]:
    """Проблемы из карточки → фразы для писем, без повторов и в том же порядке (от важных к мелким)."""
    booking = sphere.booking or "запись"
    clients = sphere.clients[0]
    words = {
        "clients": clients,
        "Clients": _capital(clients),
        "booking": booking,
        "booking_genitive": "бронирования" if booking == "бронирование" else "записи",
        "book": "бронируют" if booking == "бронирование" else "записываются",
        "to_book": "оформить бронь" if booking == "бронирование" else "записаться",
        "where_to_book": "у кого можно забронировать" if booking == "бронирование" else "к кому можно записаться",
    }
    result: list[Phrase] = []
    for problem in problems:
        for pattern, template in _PHRASES:
            if match := re.search(pattern, f"{problem} [{booking_method}]", re.I):
                phrase = _fill(template, {**words, **match.groupdict()}) if template else None
                break
        else:  # такой проблемы в таблице нет — например, её когда-то нашёл Claude
            phrase = Phrase(
                there="",
                whole=problem if problem[1:2].isupper() else problem[:1].lower() + problem[1:],  # «SEO…» не трогаем
                harm="Из-за этого часть людей уходит, так и не обратившись.",
                fix="исправить это",
                step=f"Исправить: {problem}",
                gain="Посетителю проще решиться.",
            )
        if phrase and phrase.step not in {p.step for p in result}:
            result.append(phrase)
    return result


def _fixes(a: Phrase, b: Phrase | None) -> str:
    """«добавить отзывы, а заодно понятные цены» — без второго «добавить»."""
    if b is None:
        return a.fix
    verb, _, what = b.fix.partition(" ")
    return f"{a.fix}, а заодно {what if a.fix.startswith(verb + ' ') else b.fix}"


# Проблем не нашлось. Такие сайты обычно холодные, но кнопку «Отклик» нажать можно и у них
_NO_PROBLEMS = Phrase(
    there="",
    whole="сайт у вас аккуратный, но его можно усилить",
    harm="Иногда пара мелочей заметно влияет на то, сколько людей оставят заявку.",
    fix="упростить путь от первого экрана до заявки",
    step="Короткий путь до заявки",
    gain="Тогда меньше людей уходит на полпути.",
)


# ---------------------------------------------------------------- отклик компании с сайтом

Template = Callable[[Phrase, Phrase | None], str]


@dataclass
class Letter:
    """Всё, что нужно шаблонам."""

    author: Author
    sphere: Sphere
    link: str  # «example.ru» или «instagram.com/имя»
    has_bot: bool = False


def _problem_templates(x: Letter) -> list[Template]:
    sign = x.author.signature

    def about_site(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            "Здравствуйте!",
            f"Пишу по поводу сайта {x.link}. {_capital(a.after_link)}. {a.harm}" + (f" Ещё {b.fact}." if b else ""),
            f"Могу помочь: {_fixes(a, b)}. Если интересно, бесплатно пришлю "
            "короткий разбор: что поправить в первую очередь и зачем.",
            sign,
        )

    def hint(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Добрый день! {x.author.intro}",
            f"Есть подсказка по сайту {x.sphere.place} ({x.link}): {a.after_link}. {a.harm}",
            f"Это можно исправить: {_fixes(a, b)}. Могу за 10 минут рассказать по телефону, что для этого нужно. "
            "Когда вам удобно созвониться?",
            sign,
        )

    def question(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Здравствуйте! Подскажите, кто у вас отвечает за сайт {x.link}?",
            f"Пишу, потому что {a.fact}. {a.harm}" + (f" А ещё {b.fact}." if b else ""),
            f"Делаю сайты и Telegram-ботов и могу это поправить. Начать можно с одного: {a.fix}. "
            "Рассказать, что для этого нужно и сколько займёт времени?",
            sign,
        )

    return [about_site, hint, question]


def _tidy_templates(x: Letter) -> list[Template]:
    """«Через проблему», когда проблем не нашлось: их не выдумываем, а предлагаем посмотреть на сайт глазами клиента."""
    sign = x.author.signature

    def eyes(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Здравствуйте! {x.author.intro}",
            f"Пишу по поводу сайта {x.link}. Он сделан аккуратно, явных ошибок не вижу. Но почти всегда есть место, "
            "где человек сомневается и уходит, так и не обратившись.",
            "Могу бесплатно пройти путь вашего клиента от первого экрана до заявки и прислать две-три идеи, что упростить. "
            "Прислать?",
            sign,
        )

    def steps(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Добрый день! Сайт {x.link} сделан аккуратно, поэтому предлагаю ничего не переделывать, а проверить "
            "одну вещь: сколько шагов проходит человек от первого экрана до заявки.",
            "Чем короче этот путь, тем меньше людей уходит на полпути. Делаю сайты и Telegram-ботов и могу подсказать, "
            "что здесь упростить.",
            "Интересно? Пришлю короткий список идей, это бесплатно.",
            sign,
        )

    return [eyes, steps]


def _bot_templates(x: Letter) -> list[Template]:
    """«Через выгоду»: что получат клиенты компании, если появится бот."""
    sign, sphere = x.author.signature, x.sphere

    def fits(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Здравствуйте! {x.author.intro}",
            f"Для {sphere.place} хорошо подошёл бы Telegram-бот: {sphere.benefit}. "
            "На частые вопросы бот тоже отвечает сам, без вашего участия.",
            "" if a is _NO_PROBLEMS else f"Заодно можно поправить сайт {x.link}: {a.fix}.",
            "Хотите, покажу, как это могло бы работать у вас? Это бесплатно и ни к чему не обязывает.",
            sign,
        )

    def imagine(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Добрый день! Представьте: {sphere.benefit}. Без звонков и долгой переписки.",
            f"Такого бота можно сделать для {sphere.place}, а на частые вопросы он будет отвечать сам. "
            + ("" if a is _NO_PROBLEMS else f"По сайту {x.link} тоже есть идея: {a.fix}."),
            "Если интересно, расскажу подробнее. Как вам удобнее: созвониться или обсудить здесь?",
            sign,
        )

    def idea(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Здравствуйте! Пишу по поводу сайта {x.link}. Есть идея для {sphere.place}: "
            f"Telegram-бот, который возьмёт на себя {_join(sphere.ideas[:3])}.",
            f"Как это выглядит: {sphere.benefit}.",
            "Начать можно с самого простого, а потом добавлять новое. Прислать короткий план: "
            "что бот умеет, за сколько его можно сделать и во сколько это обойдётся?",
            sign,
        )

    return [fits, imagine, idea]


def _site_templates(x: Letter) -> list[Template]:
    """«Через выгоду», если бот у компании уже есть: что даст доработка сайта."""
    sign = x.author.signature

    def more(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Здравствуйте! {x.author.intro}",
            f"Сайт {x.link} может приводить больше обращений. Например, можно {a.fix}. {a.gain}"
            + (f" А ещё {b.fix}. {b.gain}" if b else ""),
            "Хотите, бесплатно пришлю короткий план: с чего начать и что это даст?",
            sign,
        )

    def idea(a: Phrase, b: Phrase | None) -> str:
        return _paragraphs(
            f"Добрый день! Есть идея по сайту {x.sphere.place} ({x.link}): {a.fix}. {a.gain}",
            (f"Вторым шагом можно {b.fix}. {b.gain}" if b else ""),
            "Рассказать подробнее, что для этого нужно и сколько займёт времени?",
            sign,
        )

    return [more, idea]


def _short_templates(x: Letter, tidy: bool) -> list[Template]:
    name = x.author.name or NO_NAME

    def fact(a: Phrase, b: Phrase | None) -> str:
        return (
            f"Здравствуйте! Пишу по поводу сайта {x.link}: {a.after_link}. "
            f"Делаю сайты и Telegram-ботов, могу это поправить. Рассказать подробнее?\n{name}"
        )

    def hint(a: Phrase, b: Phrase | None) -> str:
        return (
            f"Добрый день! Есть подсказка по сайту {x.link}: {a.after_link}. "
            f"Прислать короткий список, что ещё стоит поправить? Это бесплатно.\n{name}"
        )

    def ideas(a: Phrase, b: Phrase | None) -> str:
        return (
            f"Здравствуйте! Сайт {x.link} сделан аккуратно, но есть пара идей, как получать с него больше обращений. "
            f"Прислать? Это бесплатно.\n{name}"
        )

    def look(a: Phrase, b: Phrase | None) -> str:
        return (
            f"Добрый день! Могу посмотреть на сайт {x.link} глазами вашего клиента и бесплатно прислать короткий список: "
            f"где человек может передумать и что здесь упростить. Прислать?\n{name}"
        )

    def bot(a: Phrase, b: Phrase | None) -> str:
        return (
            f"Здравствуйте! Делаю Telegram-ботов: {x.sphere.benefit}. "
            f"Хотите, покажу, как это могло бы работать у вас?\n{name}"
        )

    return ([ideas, look] if tidy else [fact, hint]) + ([] if x.has_bot else [bot])


# ---------------------------------------------------------------- отклик мастеру или компании без сайта


@dataclass(frozen=True)
class Way:
    """Как к мастеру записываются сейчас — и какими словами об этом писать."""

    seen: str  # если цитаты из шапки нет
    pain: str
    question: str
    busy: str  # что происходит с телефоном, пока руки заняты
    pile: str  # что накопилось к концу дня
    relief: str  # от чего избавит бот
    asked: str = ""  # pain сразу после вопроса, если обычная фраза туда не подходит


def _chat(where: str) -> Way:
    return Way(
        seen=f"Вижу, что запись у вас {where}.",
        pain="Пока вы работаете с клиентом, ответить сразу не получается, и кто-то за это время записывается в другое место.",
        question="сейчас вы сами отвечаете каждому, кто хочет записаться?",
        busy="в телефоне копятся вопросы «есть место на пятницу?»",
        pile="десяток непрочитанных сообщений",
        relief="а вам не нужно отвлекаться на переписку",
    )


WAYS = {
    "direct": _chat("через директ"),
    "messages": _chat("через личные сообщения"),
    "whatsapp": _chat("через WhatsApp"),
    "telegram": _chat("перепиской в Telegram"),
    "phone": Way(
        seen="Вижу, что запись у вас по телефону.",
        pain="Пока вы работаете с клиентом, взять трубку не получается, и кто-то за это время записывается в другое место.",
        question="сейчас вы сами отвечаете на все звонки?",
        busy="телефон всё звонит",
        pile="десяток пропущенных звонков",
        relief="а вам не нужно отвлекаться на звонки",
    ),
    "unknown": Way(
        seen="Из профиля не сразу понятно, как к вам записаться.",
        pain="Часть людей на этом шаге просто уходит, а остальные пишут, когда вы заняты и ответить не можете.",
        question="как к вам сейчас записываются?",
        busy="в телефоне копятся вопросы «есть место на пятницу?»",
        pile="десяток непрочитанных сообщений",
        relief="а вам не нужно отвлекаться на переписку",
        asked="Из профиля это не сразу понятно, и часть людей просто уходит, а остальные пишут, когда ответить вы не можете.",
    ),
}
# Профиль не открылся: о том, как мастер записывает, бот ничего не знает и не делает вид, что знает
UNREAD = Way(
    seen="",
    pain="Когда руки заняты работой, отвечать всем сразу не получается, и кто-то за это время записывается в другое место.",
    question="как к вам сейчас записываются?",
    busy="в телефоне копятся вопросы «есть место на пятницу?»",
    pile="десяток непрочитанных сообщений",
    relief="а вам не нужно отвлекаться на переписку",
)

IN_NETWORK = {"instagram": "в Instagram", "vk": "во ВКонтакте", "telegram": "в Telegram"}


def booking_line(bio: str, method: str) -> str:
    """Строка из шапки, где сказано, как записаться: «Запись в директ 💅»."""
    pattern = dict(CHANNEL_PATTERNS).get(method)
    if pattern is None:
        return ""
    for part in re.split(r"[\n•|·;]+|(?<=[.!?])\s+", bio):
        line = " ".join(part.split()).strip(" .,-–—")
        # Свой же номер телефона мастеру не цитируем, а кавычки внутри кавычек читать тяжело
        if not 5 <= len(line) <= 70 or re.search(r"[«»\"]", line) or len(re.findall(r"\d", line)) > 6:
            continue
        low = normalize(line)
        if pattern.search(low) or (method == "messages" and WRITE_RE.search(low)):
            return line
    return ""


def _master_problem(x: Letter, way: Way, seen: str, slots: str) -> list[str]:
    sign = x.author.signature
    crowd = "мастеров" if x.sphere.key == "beauty" else "малого бизнеса"
    return [
        _paragraphs(
            f"Здравствуйте! {seen}",
            way.pain,
            "Могу сделать Telegram-бота, который записывает сам: показывает свободное время, принимает запись "
            f"и накануне напоминает о визите. {slots}",
            "Хотите, покажу, как это могло бы выглядеть у вас? Это бесплатно и ни к чему не обязывает.",
            sign,
        ),
        _paragraphs(
            f"Добрый день! {seen}",
            f"Знакомая картина: руки заняты, а {way.busy}. Делаю ботов для {crowd}: "
            f"человек сам выбирает услугу и время, а вам приходит готовая запись, даже ночью. {slots}",
            "Ссылка на бота ставится прямо в шапку профиля, остальное не меняется. Показать, как это работает?",
            sign,
        ),
        _paragraphs(
            f"Здравствуйте! Вопрос про запись: {way.question}",
            f"{way.asked or way.pain} Запись можно отдать Telegram-боту: он показывает свободное время, записывает "
            f"и напоминает о визите. {slots}",
            "Рассказать подробнее, как это могло бы работать у вас?",
            sign,
        ),
    ]


def _master_benefit(x: Letter, way: Way, slots: str) -> list[str]:
    sign = x.author.signature
    crowd = "мастеров" if x.sphere.key == "beauty" else "малого бизнеса"
    return [
        _paragraphs(
            f"Здравствуйте! {x.author.intro}",
            "Есть идея для вас: бот, который ведёт запись. Человек открывает его по ссылке из профиля, выбирает услугу "
            f"и свободное время, а накануне получает напоминание. Вам приходит готовая запись. {slots}",
            "Могу показать, как такой бот выглядел бы у вас. Интересно?",
            sign,
        ),
        _paragraphs(
            f"Добрый день! Делаю Telegram-ботов для {crowd}.",
            "Такой бот сам отвечает, сколько стоит и когда свободно, записывает и напоминает о визите, "
            f"даже когда вы работаете или отдыхаете. Забытых записей становится меньше, {way.relief}. {slots}",
            "Если интересно, расскажу, как это устроено и сколько стоит.",
            sign,
        ),
        _paragraphs(
            f"Здравствуйте! Представьте: {x.sphere.benefit}. "
            f"А вы открываете телефон и видите готовое расписание на день, а не {way.pile}.",
            "Такого бота можно сделать для вас. А ещё простую страницу с ценами и примерами работ, "
            "чтобы вас находили в Яндексе и Google.",
            "Рассказать подробнее?",
            sign,
        ),
    ]


def _master_short(x: Letter, way: Way) -> list[str]:
    name = x.author.name or NO_NAME
    return [
        (
            f"Здравствуйте! Делаю ботов для записи: человек сам выбирает время, {way.relief}. "
            f"Показать, как это работает?\n{name}"
        ),
        (
            "Здравствуйте! Можно сделать так, чтобы к вам записывались по ссылке из профиля: бот покажет свободное время, "
            f"запишет и напомнит о визите. Рассказать подробнее?\n{name}"
        ),
        (
            "Добрый день! Могу сделать бота, который сам отвечает на вопросы о ценах и записывает к вам, пока вы работаете. "
            f"Интересно?\n{name}"
        ),
    ]


def _online_master(x: Letter) -> list[list[str]]:
    """Онлайн-запись уже есть — предлагаем то, чего ещё нет: свою страницу и напоминания."""
    sign, name = x.author.signature, x.author.name or NO_NAME
    problem = [
        _paragraphs(
            "Здравствуйте! Вижу, что онлайн-запись у вас уже есть, это здорово.",
            "А вот своего сайта, похоже, нет: цены, работы и отзывы приходится искать по всему профилю, "
            "а в Яндексе и Google вас найти сложно.",
            "Могу сделать простую страницу: услуги, цены, примеры работ и та же кнопка записи. "
            "Показать, как это может выглядеть?",
            sign,
        ),
        _paragraphs(
            f"Добрый день! {x.author.intro}",
            "Записаться к вам онлайн уже можно, но сначала человек хочет увидеть цены, работы и отзывы в одном месте. "
            "Сейчас для этого приходится листать весь профиль.",
            "Предлагаю собрать всё на одной странице с кнопкой записи. Хотите, покажу, как это могло бы выглядеть?",
            sign,
        ),
    ]
    benefit = [
        _paragraphs(
            f"Здравствуйте! {x.author.intro}",
            "К вашей онлайн-записи можно добавить Telegram-бота: он напомнит клиенту о визите, ответит на частые вопросы "
            "и попросит отзыв после. Меньше забытых записей, больше отзывов.",
            "Рассказать подробнее, как это работает?",
            sign,
        ),
        _paragraphs(
            "Добрый день! Есть идея, как получать больше записей из поиска.",
            "Простую страницу с вашими услугами, ценами и работами можно найти в Яндексе и Google, "
            "а кнопка на ней ведёт в вашу онлайн-запись.",
            "Если интересно, пришлю короткий план: что на ней будет и сколько это стоит.",
            sign,
        ),
    ]
    short = [
        (
            "Здравствуйте! Онлайн-запись у вас уже есть, а своей страницы с ценами и работами, похоже, нет. "
            f"Могу сделать такую, чтобы вас находили в Яндексе и Google. Показать, как это может выглядеть?\n{name}"
        ),
        (
            "Добрый день! Могу сделать бота, который напоминает вашим клиентам о записи и собирает отзывы. "
            f"Рассказать подробнее?\n{name}"
        ),
    ]
    return [problem, benefit, short]


def _company_without_site(x: Letter, network: str) -> list[list[str]]:
    """Кафе, магазин, юрист и другие, кому запись не нужна, — без сайта, только страница в соцсети."""
    sign, name, sphere = x.author.signature, x.author.name or NO_NAME, x.sphere
    where = IN_NETWORK.get(network, "в соцсети")
    problem = [
        _paragraphs(
            f"Здравствуйте! Пишу по поводу {sphere.place}: похоже, у вас нет своего сайта, только страница {where}.",
            "В Яндексе и Google такую страницу находят не всегда, а в ленте сложно быстро понять, что вы предлагаете, "
            "сколько это стоит и как обратиться.",
            "Могу сделать простой сайт: цены, фото, контакты и кнопка для заявки. Показать, как это может выглядеть?",
            sign,
        ),
        _paragraphs(
            f"Добрый день! {x.author.intro}",
            f"У {sphere.place} есть страница {where}, а сайта, похоже, нет. Те, кто ищет в Яндексе, чаще попадают "
            "к тем, у кого он есть.",
            "Предлагаю начать с одной страницы: что вы предлагаете, сколько стоит и как связаться. "
            "Хотите, покажу, как это может выглядеть?",
            sign,
        ),
    ]
    benefit = [
        _paragraphs(
            f"Здравствуйте! {x.author.intro}",
            f"Для {sphere.place} хорошо подошёл бы Telegram-бот: {sphere.benefit}. "
            "На частые вопросы бот тоже отвечает сам, без вашего участия.",
            "Хотите, покажу, как это могло бы работать у вас? Это бесплатно и ни к чему не обязывает.",
            sign,
        ),
        _paragraphs(
            f"Добрый день! Есть идея для {sphere.place}: Telegram-бот, который возьмёт на себя {_join(sphere.ideas[:3])}.",
            f"Как это выглядит: {sphere.benefit}.",
            "Прислать короткий план: что бот умеет, за сколько его можно сделать и во сколько это обойдётся?",
            sign,
        ),
    ]
    short = [
        (
            f"Здравствуйте! Делаю Telegram-ботов: {sphere.benefit}. "
            f"Хотите, покажу, как это могло бы работать у вас?\n{name}"
        ),
        (
            f"Добрый день! У {sphere.place}, похоже, нет своего сайта, только страница {where}. "
            f"Могу сделать простой сайт с ценами и кнопкой для заявки. Рассказать подробнее?\n{name}"
        ),
    ]
    return [problem, benefit, short]


# ---------------------------------------------------------------- выбор вариантов

APPROACHES = ("Через проблему", "Через выгоду", "Коротко")


def _rotate(items: list, start: int) -> list:
    start %= len(items)
    return items[start:] + items[:start]


def _render(templates: list[Template], phrases: list[Phrase], start: int) -> list[str]:
    """Варианты письма по порядку показа: первый — о самых важных проблемах, следующие — о других."""
    strong = [p for p in phrases if not p.minor] or phrases or [_NO_PROBLEMS]
    texts = []
    for shift, template in enumerate(_rotate(templates, start)):
        first = strong[shift % len(strong)]
        second = strong[(shift + 1) % len(strong)] if len(strong) > 1 else None
        texts.append(template(first, second))
    return texts


def _lead_sphere(lead: dict[str, Any]) -> Sphere:
    observations = lead.get("observations") or {}
    profile = lead.get("profile") or {}
    sphere = find_sphere(
        (10, lead.get("category") or ""),
        (6, observations.get("industry") or ""),
        (4, lead.get("name") or ""),
        (4, profile.get("category") or ""),
        (3, ", ".join(observations.get("services") or [])),
        (2, profile.get("bio") or ""),
    )
    return sphere.with_booking() if (lead.get("check") or {}).get("booking") else sphere


def _site_phrases(lead: dict[str, Any], sphere: Sphere) -> list[Phrase]:
    method = (lead.get("observations") or {}).get("booking_method") or ""
    return phrases_for(lead.get("problems") or [], sphere, method)


def _short_link(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or url).removeprefix("www.")
    if host.startswith("xn--") or ".xn--" in host:  # сайт.рф в письме должен читаться
        try:
            host = host.encode("ascii").decode("idna")
        except UnicodeError:
            pass
    return host


def _all_variants(lead: dict[str, Any], about_me: str) -> list[list[str]]:
    """Для каждого подхода — варианты текста в том порядке, в каком их показывает бот."""
    sphere = _lead_sphere(lead)
    check = lead.get("check") or {}
    x = Letter(
        author=parse_author(about_me),
        sphere=sphere,
        link=_short_link(lead.get("url") or ""),
        has_bot=bool(check.get("telegram_bot")),
    )
    # Чтобы разные компании не получали один и тот же текст, начинаем с разных шаблонов
    seed = zlib.crc32((lead.get("name") or lead.get("url") or "").encode())
    starts = (seed, seed // 7, seed // 49)

    if lead.get("kind") != "social":
        phrases = _site_phrases(lead, sphere)
        groups = [
            _problem_templates(x) if phrases else _tidy_templates(x),
            _site_templates(x) if x.has_bot else _bot_templates(x),
            _short_templates(x, tidy=not phrases),
        ]
        return [_render(group, phrases, start) for group, start in zip(groups, starts, strict=True)]

    profile, booking = lead.get("profile") or {}, lead.get("booking") or {}
    method = booking.get("method") or "unknown"
    if sphere.booking != "запись" and sphere.key != "other":
        texts = _company_without_site(x, profile.get("network") or "")
    elif method == "online":
        texts = _online_master(x)
    else:
        way = WAYS.get(method, WAYS["unknown"]) if profile.get("ok") else UNREAD
        quote = booking_line(profile.get("bio") or "", method)
        seen = f"Вижу в профиле: «{quote}»." if quote else way.seen
        slots = "Свободные окошки бот покажет сам, публиковать их вручную не придётся." if booking.get("slots") else ""
        texts = [_master_problem(x, way, seen, slots), _master_benefit(x, way, slots), _master_short(x, way)]
    return [_rotate(group, start) for group, start in zip(texts, starts, strict=True)]


def outreach_drafts(lead: dict[str, Any], about_me: str) -> list[OutreachDraft]:
    """3 черновика. Если такие уже были (lead["drafts"]), берёт следующие варианты по кругу."""
    shown = [draft.get("text") for draft in lead.get("drafts") or []]
    drafts = []
    for number, (approach, variants) in enumerate(zip(APPROACHES, _all_variants(lead, about_me), strict=True)):
        previous = shown[number] if number < len(shown) else None
        index = variants.index(previous) + 1 if previous in variants else 0
        drafts.append(OutreachDraft(approach=approach, text=variants[index % len(variants)]))
    return drafts


# ---------------------------------------------------------------- коммерческое предложение


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{number}. {item}" for number, item in enumerate(items, 1))


def _bot_step(sphere: Sphere) -> str:
    return f"Telegram-бот. Берёт на себя {_join(sphere.ideas[:3])}. {_capital(sphere.benefit)}."


def _site_plan(lead: dict[str, Any], sphere: Sphere, link: str) -> tuple[str, str, list[str], list[str]]:
    phrases = _site_phrases(lead, sphere) or [_NO_PROBLEMS]
    main = [p for p in phrases if not p.minor][:4]
    chosen = main + [p for p in phrases if p.minor][: max(0, 3 - len(main))]
    has_bot = bool((lead.get("check") or {}).get("telegram_bot"))
    steps = [f"{p.step}. {p.gain}" for p in chosen] + ([] if has_bot else [_bot_step(sphere)])
    title = "доработка сайта" if has_bot else "удобный сайт и Telegram-бот"
    return title, f"Что сейчас на сайте {link}", [f"{_capital(p.fact)}. {p.harm}" for p in chosen], steps


def _social_plan(lead: dict[str, Any], sphere: Sphere) -> tuple[str, str, list[str], list[str]]:
    profile, booking = lead.get("profile") or {}, lead.get("booking") or {}
    where = IN_NETWORK.get(profile.get("network") or "", "в соцсети")
    method = booking.get("method") or "unknown"
    now = [f"Своего сайта, похоже, нет: найти вас можно в основном {where}."]
    page = "Страница с услугами, ценами и примерами работ. Её можно найти в Яндексе и Google, а ссылку поставить в профиль."
    site = "Простой сайт: цены, фото, контакты и кнопка для заявки. Его можно найти в Яндексе и Google, а ссылку поставить в профиль."
    if sphere.booking != "запись" and sphere.key != "other":
        now.append("Чтобы узнать цены и условия, человеку приходится писать и ждать ответа.")
        return "простой сайт и Telegram-бот", "Что есть сейчас", now, [site, _bot_step(sphere)]
    if method == "online":
        now.append("Онлайн-запись уже есть, но цены, работы и отзывы приходится искать по всему профилю.")
        steps = [page, "Telegram-бот. Напоминает о визите, отвечает на частые вопросы и просит отзыв после."]
        return "своя страница и Telegram-бот", "Что есть сейчас", now, steps
    if profile.get("ok"):
        way = WAYS.get(method, WAYS["unknown"])
        now.append(f"{way.seen.replace('Вижу, что запись', 'Запись')} {way.pain}")
    steps = [
        "Telegram-бот для записи. Человек сам выбирает услугу и свободное время, а вам приходит готовая запись.",
        "Напоминания. Накануне визита бот пишет клиенту сам, забытых записей становится меньше.",
        page,
    ]
    if booking.get("slots"):
        now.append("Свободные окошки приходится публиковать вручную.")
        steps.insert(1, "Свободные окошки. Бот показывает их сам и убирает, как только кто-то записался.")
    return "Telegram-бот для записи и своя страница", "Что есть сейчас", now, steps


def proposal(lead: dict[str, Any], about_me: str) -> str:
    author = parse_author(about_me)
    sphere = _lead_sphere(lead)
    link = _short_link(lead.get("url") or "")
    plan = _social_plan(lead, sphere) if lead.get("kind") == "social" else _site_plan(lead, sphere, link)
    title, now_title, now, steps = plan
    return _paragraphs(
        f"Коммерческое предложение\n{lead.get('name') or link}: {title}",
        f"{now_title}\n{_numbered(now)}",
        f"Что предлагаю сделать\n{_numbered(steps)}",
        "Как пойдёт работа\n"
        + _numbered(
            [
                "Созвон: обсуждаем задачу, собираем тексты и фото. 1–2 дня.",
                "Макет: показываю, как всё будет выглядеть, вносим правки. 3–5 дней.",
                "Сборка и проверка на телефонах. 7–10 дней.",
                "Запуск и короткая инструкция для вас. 1–2 дня.",
            ]
        ),
        "Стоимость: [стоимость]. Сроки примерные, точные назову после созвона.",
        "Следующий шаг: ответьте на это сообщение, и договоримся о созвоне на 10–15 минут.",
        f"{author.name or NO_NAME}\n{', '.join(author.contacts) or NO_CONTACTS}",
    )

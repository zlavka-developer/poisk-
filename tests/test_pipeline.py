"""Поиск целиком: справочники → проверка → Claude → баллы. Сайты не скачиваем — проверку подменяем."""

import asyncio

import pytest

import pipeline
from claude_ai import ClaudeAuthError, ClaudeError
from pipeline import LeadFinder
from settings import Settings, load_scoring
from sources import Company, SourceError
from storage import Storage
from tests.fakes import FakeClaude, example_check, good_check


class ListSource:
    """Справочник: на каждую категорию отдаёт per_category компаний с сайтами."""

    def __init__(self, per_category: int = 3, broken: bool = False):
        self.per_category = per_category
        self.broken = broken
        self.calls: list[str] = []

    async def search(self, city, category):
        self.calls.append(category)
        yield Company("Без сайта", "", category, city, "list")
        yield Company("Страница в VK", "https://vk.com/somebody", category, city, "list")
        for i in range(self.per_category):
            prefix = "broken-" if self.broken and i == 0 else ""
            yield Company(f"{category} {i}", f"https://{prefix}{category}-{i}.ru/", category, city, "list")


class BrokenSource:
    async def search(self, city, category):
        raise SourceError("2ГИС: проверь ключ API")
        yield  # pragma: no cover


class FailingClaude(FakeClaude):
    def __init__(self, error: Exception):
        super().__init__()
        self.error = error

    async def analyze_site(self, company, check):
        self.analyzed.append(check.final_url)
        raise self.error


async def fake_check_site(url, fetcher):
    await asyncio.sleep(0)  # как настоящая загрузка: отдаёт управление другим задачам
    if "broken" in url:
        return example_check(url=url, final_url=url, ok=False, error="сайт не открылся: таймаут 20 с")
    if "good" in url:
        check = good_check()
        check.title = "Клиника «Улыбка»"
    else:
        check = example_check()
    check.url = check.final_url = url
    return check


@pytest.fixture(autouse=True)
def no_downloads(monkeypatch):
    monkeypatch.setattr(pipeline, "check_site", fake_check_site)


def make_finder(sources, claude=None) -> LeadFinder:
    return LeadFinder(
        storage=Storage(":memory:"),
        fetcher=None,
        claude=claude or FakeClaude(),
        scoring=load_scoring(),
        sources=sources,
    )


def settings(**overrides) -> Settings:
    data = dict(city="Казань", categories=["cafe"], sources=["list"], companies_per_category=2,
                max_sites_per_run=40, notify_min_score=75, parallel_checks=2)
    data.update(overrides)
    return Settings(**data)


class Inbox:
    def __init__(self, fail: bool = False):
        self.leads, self.progress, self.fail = [], [], fail

    async def notify(self, lead):
        if self.fail:
            raise RuntimeError("Telegram недоступен")
        self.leads.append(lead)

    async def report(self, text):
        self.progress.append(text)


async def test_limits_and_repeat_runs():
    source = ListSource(per_category=3)
    finder = make_finder({"list": source})
    inbox = Inbox()
    cfg = settings(categories=["cafe", "dent", "law"], max_sites_per_run=3)

    stats = await finder.run(cfg, inbox.notify, inbox.report)
    # cafe — 2 сайта (companies_per_category), dent — 1 (кончился лимит), до law не дошли
    assert source.calls == ["cafe", "dent"]
    assert (stats.found, stats.checked, stats.hot, stats.notified) == (3, 3, 3, 3)
    assert stats.no_site == 4  # «без сайта» и VK в двух категориях
    assert "max_sites_per_run" in stats.stopped
    assert sorted(lead.domain for lead in inbox.leads) == ["cafe-0.ru", "cafe-1.ru", "dent-0.ru"]
    assert inbox.progress[0] == "🔎 cafe: ищу компании в справочниках…"

    # Второй поиск: уже проверенные сайты пропускаются, Claude их не видит
    stats = await finder.run(settings(categories=["cafe", "dent", "law"]), inbox.notify)
    assert stats.skipped_known == 3
    assert stats.found == 5  # cafe-2, dent-1, dent-2, law-0, law-1
    assert not stats.stopped
    assert len(finder.claude.analyzed) == 8


async def test_cold_site_is_saved_but_not_sent():
    class GoodSource(ListSource):
        async def search(self, city, category):
            yield Company("Улыбка", "https://good-clinic.ru/", category, city, "list")

    finder = make_finder({"list": GoodSource()})
    inbox = Inbox()
    stats = await finder.run(settings(), inbox.notify)
    assert (stats.checked, stats.cold, stats.notified) == (1, 1, 0)
    assert inbox.leads == []
    assert finder.storage.get_lead_by_domain("good-clinic.ru").tier == "cold"


async def test_bad_key_stops_search_at_once():
    source = ListSource(per_category=5)
    claude = FailingClaude(ClaudeAuthError("Claude API не пускает. Проверь ANTHROPIC_API_KEY"))
    finder = make_finder({"list": source}, claude)
    stats = await finder.run(settings(categories=["cafe", "dent"], companies_per_category=5), Inbox().notify)
    assert "ANTHROPIC_API_KEY" in stats.stopped
    assert source.calls == ["cafe"]
    assert stats.checked == 0 and finder.storage.stats()["total"] == 0
    assert len(claude.analyzed) <= 2  # остальные проверки отменены


async def test_three_claude_failures_in_a_row_stop_search():
    claude = FailingClaude(ClaudeError("Claude API перегружен"))
    finder = make_finder({"list": ListSource(per_category=6)}, claude)
    stats = await finder.run(settings(companies_per_category=6, parallel_checks=1), Inbox().notify)
    assert stats.stopped == "Claude не отвечает: Claude API перегружен"
    assert stats.failed == 3 and len(claude.analyzed) == 3
    assert stats.errors[0] == "cafe-0.ru: Claude API перегружен"
    # Сайты, которые Claude не разобрал, не запоминаются — в следующий раз проверятся снова
    assert not finder.storage.is_known("cafe-0.ru")


async def test_source_errors_and_broken_sites_do_not_stop_search():
    finder = make_finder({"bad": BrokenSource(), "list": ListSource(per_category=2, broken=True)})
    inbox = Inbox(fail=True)  # Telegram тоже сломался
    stats = await finder.run(settings(categories=["cafe", "dent"], sources=["bad", "list"]), inbox.notify)
    assert stats.errors == ["2ГИС: проверь ключ API"]  # одна и та же ошибка — один раз
    assert stats.failed == 2  # broken-cafe-0 и broken-dent-0 не открылись
    assert stats.checked == 2 and stats.notified == 0
    broken = finder.storage.get_lead_by_domain("broken-cafe-0.ru")
    assert broken.tier == "error" and "таймаут" in broken.error


async def test_nothing_to_do_without_city_or_sources():
    finder = make_finder({"list": ListSource()})
    stats = await finder.run(settings(city=""), Inbox().notify)
    assert "город" in stats.stopped
    stats = await finder.run(settings(sources=["2gis"]), Inbox().notify)
    assert "DGIS_API_KEY" in stats.stopped


async def test_check_one_rechecks_known_site():
    finder = make_finder({})
    first = await finder.check_one("https://dent.ru/", "Казань")
    again = await finder.check_one("https://dent.ru/")
    assert first.id == again.id and first.tier == "hot"
    assert first.name == "Стоматология «Пример»"  # имя взято у Claude
    assert len(finder.claude.analyzed) == 2

"""Поиск клиентов целиком: справочники → проверка сайтов → Claude → баллы → уведомление."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from claude_ai import Claude, ClaudeAuthError, ClaudeError
from scoring import score_lead
from settings import ScoringConfig, Settings
from site_check import SiteFetcher, check_site
from sources import Company, Source, SourceError, is_own_site
from storage import Lead, Storage

log = logging.getLogger(__name__)

Notify = Callable[[Lead], Awaitable[None]]
Progress = Callable[[str], Awaitable[None]]


class StopRun(Exception):
    """Дальше искать бессмысленно (например, Claude не принимает ключ)."""


@dataclass
class RunStats:
    found: int = 0  # новых компаний с сайтами, взятых в проверку
    skipped_known: int = 0  # сайты, которые бот уже проверял раньше
    no_site: int = 0  # компании без своего сайта
    checked: int = 0  # сайты, по которым есть балл
    failed: int = 0  # не открылись или Claude не ответил
    hot: int = 0
    warm: int = 0
    cold: int = 0
    notified: int = 0
    errors: list[str] = field(default_factory=list)
    stopped: str = ""


class LeadFinder:
    def __init__(
        self,
        *,
        storage: Storage,
        fetcher: SiteFetcher,
        claude: Claude,
        scoring: ScoringConfig,
        sources: dict[str, Source],
    ):
        self.storage = storage
        self.fetcher = fetcher
        self.claude = claude
        self.scoring = scoring
        self.sources = sources

    async def analyze(self, company: Company) -> Lead:
        """Один сайт: техническая проверка → Claude → баллы. Результат сохраняется в базу."""
        check = await check_site(company.website, self.fetcher)
        base = {"company": company.to_dict(), "check": check.to_dict()}
        if not check.ok:
            return self.storage.save_lead(
                Lead(
                    domain=company.domain,
                    name=company.name or company.domain,
                    city=company.city,
                    category=company.category,
                    source=company.source,
                    url=check.final_url or company.website,
                    tier="error",
                    error=check.error,
                    data=base,
                )
            )

        observations = await self.claude.analyze_site(company, check)
        result = score_lead(
            check,
            observations,
            self.scoring,
            category=company.category,
            this_year=datetime.date.today().year,
            catalog_phones=company.phones,
            catalog_emails=company.emails,
            catalog_links=company.links,
        )
        return self.storage.save_lead(
            Lead(
                domain=company.domain,
                name=company.name or observations.company_name or company.domain,
                city=company.city,
                category=company.category or observations.industry,
                source=company.source,
                url=check.final_url or company.website,
                tier=result.tier,
                score=result.total,
                site_score=result.site_score,
                mobile_score=result.mobile_score,
                data={
                    **base,
                    "observations": observations.model_dump(),
                    "breakdown": result.breakdown,
                    "problems": result.problems,
                    "offers": result.offers,
                },
            )
        )

    async def check_one(self, url: str, city: str = "") -> Lead:
        """Проверка одного сайта по команде /check (даже если он уже был в базе)."""
        company = Company(name="", website=url, category="", city=city, source="manual")
        return await self.analyze(company)

    async def _collect(
        self, city: str, category: str, sources: list[Source], want: int, stats: RunStats, taken: set[str]
    ) -> list[Company]:
        """Берёт из справочников до want компаний, чьи сайты бот ещё не проверял."""
        picked: list[Company] = []
        for source in sources:
            if len(picked) >= want:
                break
            try:
                async with contextlib.aclosing(source.search(city, category)) as companies:
                    async for company in companies:
                        if not company.website or not is_own_site(company.website):
                            stats.no_site += 1
                            continue
                        domain = company.domain
                        if domain in taken or self.storage.is_known(domain):
                            stats.skipped_known += 1
                            continue
                        taken.add(domain)
                        picked.append(company)
                        if len(picked) >= want:
                            break
            except SourceError as e:
                log.warning("%s", e)
                if str(e) not in stats.errors:
                    stats.errors.append(str(e))
        return picked

    async def run(self, settings: Settings, notify: Notify, progress: Progress | None = None) -> RunStats:
        stats = RunStats()
        sources = [self.sources[name] for name in settings.sources if name in self.sources]
        if not settings.city:
            stats.stopped = "не задан город: /city Название"
            return stats
        if not sources:
            stats.stopped = "нет ни одного источника компаний: добавь ключ DGIS_API_KEY или YANDEX_API_KEY либо источник osm"
            return stats

        budget = settings.max_sites_per_run
        semaphore = asyncio.Semaphore(settings.parallel_checks)
        taken: set[str] = set()
        failures = 0

        async def process(company: Company) -> None:
            nonlocal failures
            async with semaphore:
                try:
                    lead = await self.analyze(company)
                except ClaudeAuthError as e:
                    raise StopRun(str(e)) from e
                except ClaudeError as e:
                    stats.failed += 1
                    stats.errors.append(f"{company.domain}: {e}")
                    failures += 1
                    if failures >= 3:
                        raise StopRun(f"Claude не отвечает: {e}") from e
                    return
                except Exception:
                    log.exception("Не получилось проверить %s", company.website)
                    stats.failed += 1
                    return
                failures = 0
            if lead.tier == "error":
                stats.failed += 1
                return
            stats.checked += 1
            setattr(stats, lead.tier, getattr(stats, lead.tier) + 1)
            log.info("%s — %s, %s/100 (%s)", lead.domain, lead.name, lead.score, lead.tier)
            if lead.score >= settings.notify_min_score:
                try:
                    await notify(lead)
                    stats.notified += 1
                except Exception:
                    log.exception("Не получилось отправить карточку %s", lead.domain)

        for category in settings.categories:
            if budget <= 0:
                stats.stopped = f"проверено {settings.max_sites_per_run} сайтов — это предел одного поиска (max_sites_per_run)"
                break
            want = min(settings.companies_per_category, budget)
            if progress:
                await progress(f"🔎 {category}: ищу компании в справочниках…")
            companies = await self._collect(settings.city, category, sources, want, stats, taken)
            if not companies:
                continue
            budget -= len(companies)
            stats.found += len(companies)
            if progress:
                await progress(f"🔎 {category}: проверяю сайтов — {len(companies)}…")
            stop_reason = ""
            try:
                async with asyncio.TaskGroup() as group:
                    for company in companies:
                        group.create_task(process(company))
            except* StopRun as group_error:
                stop_reason = str(group_error.exceptions[0])
            if stop_reason:
                stats.stopped = stop_reason
                break
        return stats

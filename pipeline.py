"""Поиск клиентов целиком: справочники → проверка сайтов → разбор → баллы → уведомление.

Разбирает сайт Claude (claude_ai.py) или, если ключа нет, код по правилам (rules.py).
Компании и мастера без своего сайта, но с Instagram, VK или Telegram проверяются отдельно:
бот читает шапку профиля (social.py) и считает балл кодом (score_social) — Claude тут не нужен.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from analysis import AnalysisError, Analyst
from scoring import score_lead, score_social
from settings import ScoringConfig, Settings
from site_check import SiteFetcher, check_site
from social import Booking, SocialReader, detect_booking, parse_social_url, profile_key, profile_url, social_links
from sources import Company, Source, SourceError, is_own_site
from storage import Lead, Storage

log = logging.getLogger(__name__)

Notify = Callable[[Lead], Awaitable[None]]
Progress = Callable[[str], Awaitable[None]]


class StopRun(Exception):
    """Дальше искать бессмысленно (например, Claude не принимает ключ)."""


@dataclass
class RunStats:
    found: int = 0  # новых компаний, взятых в проверку (сайты и профили)
    skipped_known: int = 0  # сайты и профили, которые бот уже проверял раньше
    no_site: int = 0  # компании без своего сайта и без соцсетей
    checked: int = 0  # сайты, по которым есть балл
    socials_checked: bool = False  # смотрел ли бот соцсети компаний без сайта
    socials: int = 0  # профили в соцсетях (компании без сайта), по которым есть балл
    socials_unread: int = 0  # из них шапку профиля прочитать не удалось
    instagram_blocked: bool = False  # Instagram не показал профиль без входа
    failed: int = 0  # не открылись или не получилось разобрать
    hot: int = 0
    warm: int = 0
    cold: int = 0
    notified: int = 0
    categories_done: int = 0  # с какой категории начать следующий поиск
    errors: list[str] = field(default_factory=list)
    stopped: str = ""


class LeadFinder:
    def __init__(
        self,
        *,
        storage: Storage,
        fetcher: SiteFetcher,
        analyst: Analyst,
        scoring: ScoringConfig,
        sources: dict[str, Source],
        social: SocialReader | None = None,
    ):
        self.storage = storage
        self.fetcher = fetcher
        self.analyst = analyst
        self.scoring = scoring
        self.sources = sources
        self.social = social

    async def analyze(self, company: Company) -> Lead:
        """Один сайт: техническая проверка → разбор текста → баллы. Результат сохраняется в базу."""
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

        observations = await self.analyst.analyze_site(company, check)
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

    async def analyze_social(self, company: Company, urls: list[str]) -> Lead:
        """Компания без сайта: читаем шапку профиля (первый, который открылся) и считаем балл."""
        if self.social is None:
            raise RuntimeError("проверка соцсетей выключена")
        profile = None
        for url in urls:
            current = await self.social.read(url)
            if profile is None or current.ok:
                profile = current
            if current.ok:
                break
        if profile is None or not profile.network:
            raise ValueError(f"нет профиля в соцсетях: {urls}")
        booking = detect_booking(profile.bio, profile.links) if profile.ok else Booking()
        result = score_social(
            profile,
            booking,
            self.scoring,
            category=company.category,
            catalog_phones=company.phones,
            catalog_links=company.links,
        )
        return self.storage.save_lead(
            Lead(
                domain=profile.key,
                name=company.name or profile.name or profile.username,
                city=company.city,
                category=company.category or profile.category,
                source=company.source,
                url=profile.url,
                tier=result.tier,
                score=result.total,
                data={
                    "kind": "social",
                    "company": company.to_dict(),
                    "profile": profile.to_dict(),
                    "booking": booking.to_dict(),
                    "observations": {"industry": company.category or profile.category},
                    "breakdown": result.breakdown,
                    "problems": result.problems,
                    "offers": result.offers,
                },
            )
        )

    async def check_social(self, url: str, city: str = "") -> Lead:
        """Проверка одного профиля Instagram, VK или Telegram по команде /check."""
        parsed = parse_social_url(url)
        if not parsed:
            raise ValueError("это не профиль Instagram, VK или Telegram")
        company = Company(name="", website="", category="", city=city, source="manual")
        return await self.analyze_social(company, [profile_url(*parsed)])

    async def _collect(
        self,
        city: str,
        category: str,
        sources: list[Source],
        want_sites: int,
        want_socials: int,
        stats: RunStats,
        taken: set[str],
    ) -> tuple[list[Company], list[tuple[Company, list[str]]]]:
        """Берёт из справочников новые сайты и профили компаний без сайта, которые бот ещё не проверял."""
        sites: list[Company] = []
        socials: list[tuple[Company, list[str]]] = []

        def full() -> bool:
            return len(sites) >= want_sites and len(socials) >= want_socials

        for source in sources:
            if full():
                break
            try:
                async with contextlib.aclosing(source.search(city, category)) as companies:
                    async for company in companies:
                        if company.website and is_own_site(company.website):
                            if len(sites) >= want_sites:
                                continue
                            domain = company.domain
                            if domain in taken or self.storage.is_known(domain):
                                stats.skipped_known += 1
                                continue
                            taken.add(domain)
                            sites.append(company)
                        else:
                            urls = social_links(company.website, company.links) if stats.socials_checked else []
                            if not urls:
                                stats.no_site += 1
                                continue
                            if len(socials) >= want_socials:
                                continue
                            keys = [profile_key(*parsed) for parsed in map(parse_social_url, urls) if parsed]
                            if any(key in taken or self.storage.is_known(key) for key in keys):
                                stats.skipped_known += 1
                                continue
                            taken.update(keys)
                            socials.append((company, urls))
                        if full():
                            break
            except SourceError as e:
                log.warning("%s", e)
                if str(e) not in stats.errors:
                    stats.errors.append(str(e))
        return sites, socials

    async def run(self, settings: Settings, notify: Notify, progress: Progress | None = None) -> RunStats:
        stats = RunStats()
        sources = [self.sources[name] for name in settings.sources if name in self.sources]
        if not settings.city:
            stats.stopped = "не задан город: /city Название"
            return stats
        if not sources:
            stats.stopped = "нет ни одного источника компаний: добавь ключ DGIS_API_KEY или YANDEX_API_KEY либо источник osm"
            return stats

        site_budget = settings.max_sites_per_run
        social_budget = settings.max_socials_per_run if settings.check_socials and self.social else 0
        stats.socials_checked = social_budget > 0
        semaphore = asyncio.Semaphore(settings.parallel_checks)
        taken: set[str] = set()
        failures = 0

        async def deliver(lead: Lead) -> None:
            setattr(stats, lead.tier, getattr(stats, lead.tier) + 1)
            log.info("%s — %s, %s/100 (%s)", lead.domain, lead.name, lead.score, lead.tier)
            if lead.score >= settings.notify_min_score:
                try:
                    await notify(lead)
                    stats.notified += 1
                except Exception:
                    log.exception("Не получилось отправить карточку %s", lead.domain)

        async def process(company: Company) -> None:
            nonlocal failures
            async with semaphore:
                try:
                    lead = await self.analyze(company)
                except AnalysisError as e:
                    if e.fatal:
                        raise StopRun(str(e)) from e
                    stats.failed += 1
                    stats.errors.append(f"{company.domain}: {e}")
                    failures += 1
                    if failures >= 3:
                        raise StopRun(f"{self.analyst.name} не отвечает: {e}") from e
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
            await deliver(lead)

        async def process_social(company: Company, urls: list[str]) -> None:
            async with semaphore:
                try:
                    lead = await self.analyze_social(company, urls)
                except Exception:
                    log.exception("Не получилось проверить профиль %s", urls[0])
                    stats.failed += 1
                    return
            stats.socials += 1
            profile = lead.data.get("profile") or {}
            if not profile.get("ok"):
                stats.socials_unread += 1
                if profile.get("network") == "instagram" and "без входа" in str(profile.get("error")):
                    stats.instagram_blocked = True
            await deliver(lead)

        for category in settings.categories:
            if site_budget <= 0 and social_budget <= 0:
                limits = [f"сайтов — {settings.max_sites_per_run} (max_sites_per_run)"]
                if stats.socials_checked:
                    limits.append(f"профилей — {settings.max_socials_per_run} (max_socials_per_run)")
                stats.stopped = "проверил столько, сколько можно за один поиск: " + ", ".join(limits)
                break
            want_sites = min(settings.companies_per_category, site_budget)
            want_socials = min(settings.companies_per_category, social_budget)
            if progress:
                await progress(f"🔎 {category}: ищу компании в справочниках…")
            sites, socials = await self._collect(
                settings.city, category, sources, want_sites, want_socials, stats, taken
            )
            stats.categories_done += 1
            if not sites and not socials:
                continue
            site_budget -= len(sites)
            social_budget -= len(socials)
            stats.found += len(sites) + len(socials)
            if progress:
                what = [f"сайтов — {len(sites)}"] if sites else []
                what += [f"профилей без сайта — {len(socials)}"] if socials else []
                await progress(f"🔎 {category}: проверяю {', '.join(what)}…")
            stop_reason = ""
            try:
                async with asyncio.TaskGroup() as group:
                    for company in sites:
                        group.create_task(process(company))
                    for company, urls in socials:
                        group.create_task(process_social(company, urls))
            except* StopRun as group_error:
                stop_reason = str(group_error.exceptions[0])
            if stop_reason:
                stats.stopped = stop_reason
                break
        return stats

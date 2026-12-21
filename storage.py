"""База бота (SQLite): проверенные сайты, найденные клиенты и настройки из Telegram."""

from __future__ import annotations

import datetime
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    site_score INTEGER NOT NULL DEFAULT 0,
    mobile_score INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new',
    error TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '{}',
    drafts TEXT NOT NULL DEFAULT '[]',
    proposal TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS leads_score ON leads (tier, score);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Статусы клиента
NEW, IN_WORK, REJECTED = "new", "in_work", "rejected"
# tier: hot / warm / cold — по баллу, error — сайт не удалось проверить


def now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


@dataclass
class Lead:
    domain: str
    name: str = ""
    city: str = ""
    category: str = ""
    source: str = ""
    url: str = ""
    tier: str = ""
    score: int = 0
    site_score: int = 0
    mobile_score: int = 0
    status: str = NEW
    error: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    drafts: list[dict[str, str]] = field(default_factory=list)
    proposal: str = ""
    id: int | None = None
    created_at: str = ""

    @property
    def problems(self) -> list[str]:
        return self.data.get("problems") or []

    @property
    def offers(self) -> list[str]:
        return self.data.get("offers") or []

    @property
    def observations(self) -> dict[str, Any]:
        return self.data.get("observations") or {}

    @property
    def company(self) -> dict[str, Any]:
        return self.data.get("company") or {}

    @property
    def kind(self) -> str:
        """site — проверяли сайт; social — сайта нет, смотрели профиль в Instagram, VK или Telegram."""
        return self.data.get("kind") or "site"

    @property
    def profile(self) -> dict[str, Any]:
        return self.data.get("profile") or {}

    @property
    def booking(self) -> dict[str, Any]:
        return self.data.get("booking") or {}

    def context(self) -> dict[str, Any]:
        """Всё, что нужно для отклика и коммерческого предложения."""
        return {
            "kind": self.kind,
            "name": self.name,
            "category": self.category,
            "city": self.city,
            "url": self.url,
            "site_score": self.site_score,
            "mobile_score": self.mobile_score,
            "problems": self.problems,
            "offers": self.offers,
            "observations": self.observations,
            "profile": self.profile,
            "booking": self.booking,
            "check": self.data.get("check") or {},
            "drafts": self.drafts,
        }


class Storage:
    def __init__(self, path: str | Path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # ---- настройки, заданные из Telegram (город, категории, владелец…)

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        self.db.commit()

    # ---- клиенты

    def is_known(self, domain: str) -> bool:
        return self.db.execute("SELECT 1 FROM leads WHERE domain = ?", (domain,)).fetchone() is not None

    def save_lead(self, lead: Lead) -> Lead:
        """Сохраняет проверку сайта. Если сайт уже был, обновляет данные и стирает старые
        черновики и предложение (они писались по прошлой проверке). Статус не трогает."""
        stamp = now()
        values = {
            "name": lead.name,
            "city": lead.city,
            "category": lead.category,
            "source": lead.source,
            "url": lead.url,
            "tier": lead.tier,
            "score": lead.score,
            "site_score": lead.site_score,
            "mobile_score": lead.mobile_score,
            "error": lead.error,
            "data": json.dumps(lead.data, ensure_ascii=False),
        }
        columns = ", ".join(values)
        placeholders = ", ".join(f":{k}" for k in values)
        updates = ", ".join(f"{k} = excluded.{k}" for k in values)
        self.db.execute(
            f"INSERT INTO leads (domain, created_at, updated_at, {columns}) "
            f"VALUES (:domain, :stamp, :stamp, {placeholders}) "
            f"ON CONFLICT(domain) DO UPDATE SET updated_at = excluded.updated_at, "
            f"drafts = '[]', proposal = '', {updates}",
            {"domain": lead.domain, "stamp": stamp, **values},
        )
        self.db.commit()
        saved = self.get_lead_by_domain(lead.domain)
        assert saved is not None
        return saved

    def _row_to_lead(self, row: sqlite3.Row) -> Lead:
        return Lead(
            id=row["id"],
            domain=row["domain"],
            created_at=row["created_at"],
            name=row["name"],
            city=row["city"],
            category=row["category"],
            source=row["source"],
            url=row["url"],
            tier=row["tier"],
            score=row["score"],
            site_score=row["site_score"],
            mobile_score=row["mobile_score"],
            status=row["status"],
            error=row["error"],
            data=json.loads(row["data"] or "{}"),
            drafts=json.loads(row["drafts"] or "[]"),
            proposal=row["proposal"],
        )

    def get_lead(self, lead_id: int) -> Lead | None:
        row = self.db.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return self._row_to_lead(row) if row else None

    def get_lead_by_domain(self, domain: str) -> Lead | None:
        row = self.db.execute("SELECT * FROM leads WHERE domain = ?", (domain,)).fetchone()
        return self._row_to_lead(row) if row else None

    def set_status(self, lead_id: int, status: str) -> None:
        self.db.execute(
            "UPDATE leads SET status = ?, updated_at = ? WHERE id = ?", (status, now(), lead_id)
        )
        self.db.commit()

    def save_drafts(self, lead_id: int, drafts: list[dict[str, str]]) -> None:
        self.db.execute(
            "UPDATE leads SET drafts = ?, updated_at = ? WHERE id = ?",
            (json.dumps(drafts, ensure_ascii=False), now(), lead_id),
        )
        self.db.commit()

    def save_proposal(self, lead_id: int, text: str) -> None:
        self.db.execute(
            "UPDATE leads SET proposal = ?, updated_at = ? WHERE id = ?", (text, now(), lead_id)
        )
        self.db.commit()

    def forget_texts(self) -> None:
        """Стирает готовые черновики и предложения (сменилась подпись). По кнопке бот соберёт новые."""
        self.db.execute("UPDATE leads SET drafts = '[]', proposal = ''")
        self.db.commit()

    def top_leads(self, limit: int = 10, statuses: tuple[str, ...] = (NEW, IN_WORK)) -> list[Lead]:
        marks = ", ".join("?" for _ in statuses)
        rows = self.db.execute(
            f"SELECT * FROM leads WHERE tier IN ('hot', 'warm') AND status IN ({marks}) "
            "ORDER BY status = 'in_work' DESC, score DESC, id DESC LIMIT ?",
            (*statuses, limit),
        ).fetchall()
        return [self._row_to_lead(r) for r in rows]

    def stats(self) -> dict[str, int]:
        result = {"total": 0, "hot": 0, "warm": 0, "cold": 0, "error": 0, "in_work": 0, "rejected": 0}
        for row in self.db.execute("SELECT tier, COUNT(*) AS n FROM leads GROUP BY tier"):
            result[row["tier"] or "error"] = result.get(row["tier"] or "error", 0) + row["n"]
            result["total"] += row["n"]
        for row in self.db.execute("SELECT status, COUNT(*) AS n FROM leads GROUP BY status"):
            if row["status"] in (IN_WORK, REJECTED):
                result[row["status"]] = row["n"]
        return result

from storage import IN_WORK, NEW, REJECTED, Lead, Storage


def lead(domain: str, tier: str = "hot", score: int = 80, **extra) -> Lead:
    return Lead(domain=domain, name=domain, url=f"https://{domain}/", tier=tier, score=score, **extra)


def test_save_and_update_keeps_status(tmp_path):
    path = tmp_path / "data" / "leads.db"  # папка создаётся сама
    storage = Storage(path)
    saved = storage.save_lead(lead("example.ru", data={"problems": ["нет meta viewport"]}))
    assert saved.id is not None and saved.status == NEW and saved.created_at
    assert saved.problems == ["нет meta viewport"]
    assert storage.is_known("example.ru") and not storage.is_known("other.ru")

    storage.set_status(saved.id, IN_WORK)
    storage.save_drafts(saved.id, [{"approach": "коротко", "text": "Здравствуйте!"}])
    storage.save_proposal(saved.id, "КП")
    assert storage.get_lead(saved.id).drafts[0]["text"] == "Здравствуйте!"

    # Сайт проверили заново: данные новые, статус прежний, старые черновики стёрты
    again = storage.save_lead(lead("example.ru", tier="warm", score=60))
    assert again.id == saved.id
    assert (again.tier, again.score, again.status) == ("warm", 60, IN_WORK)
    assert again.drafts == [] and again.proposal == ""
    storage.close()

    # База живёт в файле и переживает перезапуск
    reopened = Storage(path)
    assert reopened.get_lead_by_domain("example.ru").score == 60
    reopened.close()


def test_settings_roundtrip():
    storage = Storage(":memory:")
    assert storage.get_setting("city") is None
    assert storage.get_setting("city", "—") == "—"
    storage.set_setting("city", "Казань")
    storage.set_setting("categories", ["Кафе", "Юристы"])
    storage.set_setting("city", "Самара")
    assert storage.get_setting("city") == "Самара"
    assert storage.get_setting("categories") == ["Кафе", "Юристы"]


def test_top_leads_and_stats():
    storage = Storage(":memory:")
    hot = storage.save_lead(lead("hot.ru", "hot", 90))
    warm = storage.save_lead(lead("warm.ru", "warm", 55))
    work = storage.save_lead(lead("work.ru", "warm", 51))
    rejected = storage.save_lead(lead("no.ru", "hot", 95))
    storage.save_lead(lead("cold.ru", "cold", 20))
    storage.save_lead(lead("broken.ru", "error", 0, error="timeout"))
    storage.set_status(work.id, IN_WORK)
    storage.set_status(rejected.id, REJECTED)

    top = [x.domain for x in storage.top_leads()]
    assert top == ["work.ru", "hot.ru", "warm.ru"]  # сначала «в работе», потом по баллу
    assert [x.domain for x in storage.top_leads(limit=1)] == ["work.ru"]
    assert hot.id and warm.id

    stats = storage.stats()
    assert stats == {"total": 6, "hot": 2, "warm": 2, "cold": 1, "error": 1, "in_work": 1, "rejected": 1}


def test_forget_texts():
    storage = Storage(":memory:")
    for domain in ("one.ru", "two.ru"):
        saved = storage.save_lead(lead(domain, "hot", 90))
        storage.save_drafts(saved.id, [{"approach": "Коротко", "text": "Привет"}])
        storage.save_proposal(saved.id, "Предложение")
        storage.set_status(saved.id, IN_WORK)
    storage.forget_texts()
    for domain in ("one.ru", "two.ru"):
        again = storage.get_lead_by_domain(domain)
        assert (again.drafts, again.proposal) == ([], "")
        assert (again.score, again.status) == (90, IN_WORK)  # остальное на месте

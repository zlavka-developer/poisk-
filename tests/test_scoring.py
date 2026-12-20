"""Код — считает: баллы по правилам из config/scoring.yaml."""

from settings import load_scoring, load_settings
from scoring import mobile_score, score_lead, site_score
from tests.fakes import THIS_YEAR, example_check, good_check, observations

CFG = load_scoring()


def test_config_from_repo_adds_up_to_100():
    assert sum(CFG.max_points.values()) == 100
    assert sum(CFG.site_checks.values()) == 100
    assert sum(CFG.mobile_checks.values()) == 100
    assert (CFG.hot, CFG.warm) == (75, 50)
    settings = load_settings()
    assert len(settings.categories) == 21 and settings.notify_min_score == 75


def test_example_from_video_is_hot():
    result = score_lead(example_check(), observations(), CFG, category="Стоматология", this_year=THIS_YEAR)

    assert result.tier == "hot", result.breakdown
    assert result.total >= 75
    assert result.site_score < 60 and result.mobile_score < 50
    assert result.problems[:3] == [
        "нет meta viewport",
        "нет призывов к действию и форм",
        "онлайн-запись не обнаружена",
    ]
    assert result.offers[:3] == ["Улучшение мобильной версии", "Оптимизация конверсии", "Онлайн-запись"]
    assert "запись только по телефону" in result.problems
    assert sum(item["points"] for item in result.breakdown.values()) == result.total or abs(
        sum(item["points"] for item in result.breakdown.values()) - result.total
    ) < 1
    assert set(result.breakdown) == set(CFG.max_points)


def test_good_site_is_not_hot():
    obs = observations(
        booking_method="online",
        repetitive_requests=False,
        automation_ideas=[],
        problems=[],
        commercial_potential="medium",
    )
    result = score_lead(good_check(), obs, CFG, category="Стоматология", this_year=THIS_YEAR)
    assert result.site_score >= 90 and result.mobile_score == 100
    assert result.breakdown["website_improvement"]["points"] == 0
    assert result.tier != "hot"


def test_booking_not_needed_for_lawyers():
    obs = observations(industry="юридические услуги", booking_relevant=False)
    check = example_check()
    with_booking_needed = site_score(check, CFG, booking_relevant=True)
    assert site_score(check, CFG, booking_relevant=False) == with_booking_needed + 10
    result = score_lead(check, obs, CFG, category="Юристы", this_year=THIS_YEAR)
    assert "онлайн-запись не обнаружена" not in result.problems


def test_old_copyright_and_slow_site_are_problems():
    check = example_check(copyright_year=THIS_YEAR - 6, seconds=6.5)
    result = score_lead(check, observations(), CFG, this_year=THIS_YEAR)
    assert f"© {THIS_YEAR - 6} — сайт давно не обновляли" in result.problems
    assert "главная грузится 6.5 с" in result.problems
    assert mobile_score(check, CFG) < mobile_score(example_check(), CFG)


def test_contacts_from_catalog_count():
    check = example_check(phones=[], emails=[])
    without = score_lead(check, observations(), CFG, this_year=THIS_YEAR)
    with_catalog = score_lead(
        check,
        observations(),
        CFG,
        this_year=THIS_YEAR,
        catalog_phones=["+7 843 000-00-00"],
        catalog_links={"telegram": "https://t.me/clinic"},
    )
    assert with_catalog.breakdown["contact"]["points"] > without.breakdown["contact"]["points"]


def test_low_confidence_lowers_score():
    sure = score_lead(example_check(), observations(), CFG, this_year=THIS_YEAR)
    unsure = score_lead(example_check(text="мало"), observations(confidence="low"), CFG, this_year=THIS_YEAR)
    assert unsure.breakdown["data_confidence"]["points"] < sure.breakdown["data_confidence"]["points"]

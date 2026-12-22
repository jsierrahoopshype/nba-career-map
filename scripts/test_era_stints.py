"""Stints cut at a franchise rename, and put back together for counting.

    python3 scripts/test_era_stints.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import era_stints as es  # noqa: E402
import prerender  # noqa: E402
import wiki_parser  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def cut(team, years, **kw):
    return [(s["team"], s["years"], s.get("city"))
            for s in es.split({"team": team, "years": years, **kw})]


def test_splits():
    assert cut("Oklahoma City Thunder", "2007–2016") == [
        ("Seattle SuperSonics", "2007–2008", "Seattle"),
        ("Oklahoma City Thunder", "2008–2016", "Oklahoma City")]
    assert cut("Seattle SuperSonics / Oklahoma City Thunder", "2006-2009")[1][0] \
        == "Oklahoma City Thunder"
    assert [c[:2] for c in cut("Charlotte Hornets", "2011–2019")] == [
        ("Charlotte Bobcats", "2011–2014"), ("Charlotte Hornets", "2014–2019")]
    assert cut("New Orleans Hornets", "2003-2011") == [
        ("New Orleans Hornets", "2003-2005", "New Orleans"),
        ("New Orleans/Oklahoma City Hornets", "2005-2007", "Oklahoma City"),
        ("New Orleans Hornets", "2007-2011", "New Orleans")]
    assert cut("Golden State Warriors", "2009–present") == [
        ("Golden State Warriors", "2009–2019", "Oakland"),
        ("Golden State Warriors", "2019–present", "San Francisco")]
    # two-digit end years are read as years
    assert len(cut("Charlotte Hornets", "2013–15")) == 2
    print("test_splits PASS")


def test_what_is_left_alone():
    assert cut("Seattle SuperSonics", "2006-2008") == [
        ("Seattle SuperSonics", "2006-2008", "Seattle")]
    # a bare boundary year keeps the name it was stored under
    assert cut("New Jersey Nets", "2012")[0][0] == "New Jersey Nets"
    assert cut("Golden State Warriors", "2019")[0][2] == "Oakland"
    # G League namesake, foreign clubs, and spans that are not one range
    assert cut("San Diego Clippers", "2024–2026") == [("San Diego Clippers", "2024–2026", None)]
    assert cut("Real Madrid", "2005-2015") == [("Real Madrid", "2005-2015", None)]
    assert len(cut("Oklahoma City Thunder", "2007, 2009–2012")) == 1
    print("test_what_is_left_alone PASS")


def test_the_three_baltimore_bullets():
    for stored in ("Baltimore Bullets", "Chicago Packers"):
        assert cut(stored, "1949-1950")[0][0] == es.OLD_BULLETS
        assert cut(stored, "1958-1959")[0][0] == es.EASTERN_BULLETS
    assert [c[0] for c in cut("Baltimore Bullets", "1961-1965")] == [
        "Chicago Packers", "Chicago Zephyrs", "Baltimore Bullets"]
    assert prerender.franchise_of(es.OLD_BULLETS, "1949-1950") is None
    assert prerender.franchise_of("Baltimore Bullets", "1965") == "Washington Wizards"
    print("test_the_three_baltimore_bullets PASS")


def test_idempotent_and_joined():
    p = {"player": "X", "current_team": "Oklahoma City Thunder", "career_history": [
        {"team": "Oklahoma City Thunder", "years": "2007–2016"}]}
    assert es.apply([p]) and not es.apply([p])
    # an assignment sorted between the pieces does not break the stay
    p["career_history"].insert(1, {"team": "Tulsa 66ers", "years": "2008"})
    stays = es.joined(p["career_history"])
    assert [(s["teams"], s["years"]) for s in stays] == [
        (["Seattle SuperSonics", "Oklahoma City Thunder"], "2007–2016"),
        (["Tulsa 66ers"], "2008")]
    # two separate stints at one team stay two
    assert len(es.joined([{"team": "Phoenix Suns", "years": "2004-2005"},
                          {"team": "Phoenix Suns", "years": "2005-2006"}])) == 2
    print("test_idempotent_and_joined PASS")


def test_a_split_player_still_updates():
    """The reason fresh parses are split before _richer(): same length wins."""
    import update_careers as uc
    stored = {"career_history": [{"team": "Brooklyn Nets", "years": "2008–2017"},
                                 {"team": "LA Clippers", "years": "2025–present"}]}
    fresh = {"career_history": [{"team": "Brooklyn Nets", "years": "2008–2017"},
                                {"team": "LA Clippers", "years": "2025–2026"}]}
    es.apply([stored])
    assert not uc._richer(fresh["career_history"], stored["career_history"])
    es.apply([fresh])
    assert uc._richer(fresh["career_history"], stored["career_history"])
    src = (ROOT / "scripts" / "update_careers.py").read_text(encoding="utf-8")
    assert src.index("era_stints.apply([fresh])") < src.index("use_fresh = fresh_valid")
    print("test_a_split_player_still_updates PASS")


def test_stored_data():
    for name in ("data/players/nba_players_careers.json", "nba_players_careers_READY.json"):
        players = json.loads((ROOT / name).read_text(encoding="utf-8"))
        by = {p["player"]: p for p in players}
        assert not es.apply(players), f"{name} has an unsplit stint"
        assert len(prerender._clubs(by["Kevin Durant"]["career_history"])) == 5
        teams = {s["team"] for p in players for s in p["career_history"]}
        assert "Cedevita Zagreb" not in teams and "Zagreb" not in teams
    print("test_stored_data PASS")


def test_nowrapped_college_is_kept():
    assert wiki_parser._college_text(
        "* [[A|Kansas]] (1990–1991)\n* {{nowrap|[[B|Northwestern Oklahoma State]] (1993–1994)}}"
    ) == "* Kansas (1990–1991) * Northwestern Oklahoma State (1993–1994)"
    print("test_nowrapped_college_is_kept PASS")


if __name__ == "__main__":
    test_splits()
    test_what_is_left_alone()
    test_the_three_baltimore_bullets()
    test_idempotent_and_joined()
    test_a_split_player_still_updates()
    test_stored_data()
    test_nowrapped_college_is_kept()
    print("ALL PASS")

"""No two players may share a Wikipedia article or a Wikidata item.

A shared one means one of them carries the other man's career, birth date and
birthplace: "Freddie Lewis (1921)" was the 1943 one's copy until December 2026.
The fix for a new pair is an entry in data/players/player_url_overrides.json
(scripts/resolve_player_urls.py), which the nightly run reads first.

Run: python3 scripts/test_unique_people.py
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import player_urls  # noqa: E402
from names import title_from_url  # noqa: E402

PLAYERS = Path(__file__).resolve().parent.parent / "data" / "players"
CAREERS = json.loads((PLAYERS / "nba_players_careers.json").read_text(encoding="utf-8"))
BIO = json.loads((PLAYERS / "player_bio.json").read_text(encoding="utf-8"))
OLD, YOUNG = "Freddie Lewis (1921)", "Freddie Lewis (1943)"


def shared(pairs):
    by_key = defaultdict(list)
    for player, key in pairs:
        if key:
            by_key[key].append(player)
    return {k: v for k, v in by_key.items() if len(v) > 1}


def test_no_two_players_share_a_wikipedia_article():
    # the title's own punctuation counts: "Jim Jones" and "Jim Jones (basketball)" are two
    got = shared((p["player"], title_from_url(p.get("wikipedia_url") or "").casefold()) for p in CAREERS)
    assert len(CAREERS) > 5000 and not got, got


def test_no_two_players_share_a_wikidata_item():
    got = shared((name, b.get("wikidata_id")) for name, b in BIO.items())
    assert len(BIO) > 5000 and not got, got


def test_the_check_sees_a_shared_article():
    assert shared([("A", "x"), ("B", "x"), ("C", "")]) == {"x": ["A", "B"]}


def test_the_two_freddie_lewises():
    rows = {p["player"]: p for p in CAREERS if p["player"] in (OLD, YOUNG)}
    teams = {n: [s["team"] for s in r["career_history"]] for n, r in rows.items()}
    assert "Indianapolis Jets" in teams[OLD] and "Philadelphia Warriors" in teams[OLD], teams
    assert "Indiana Pacers" in teams[YOUNG] and not set(teams[OLD]) & set(teams[YOUNG]), teams
    assert "Eastern Kentucky" in rows[OLD]["college"] and "Arizona State" in rows[YOUNG]["college"]
    assert BIO[OLD]["birth_date"] == "1921-01-06" and BIO[OLD]["death_date"] == "1994-12-27", BIO[OLD]
    assert BIO[YOUNG]["birth_date"] == "1943-07-01" and BIO[YOUNG]["birth_place"] == "Huntington", BIO[YOUNG]
    # what the nightly run reads first, so it cannot go back
    assert player_urls.override_title(OLD) == "Fred Lewis (basketball, born 1921)"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "PASS")

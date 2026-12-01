"""Tests for the dashboard data layer (build_dashboard_data + transaction log).

Offline / self-contained: builds widgets from hand-made fixtures covering the
edge cases called out in the phase-1 spec (zero-country rookies, single-alumnus
teams, boomerang vs contiguous/loan patterns), and exercises the append-only
transaction ledger. Run: python3 scripts/test_dashboard.py
"""
from __future__ import annotations

import datetime
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_dashboard_data as b  # noqa: E402
import update_careers as u  # noqa: E402

# A fixed reference date for widget tests that aren't exercising the
# freshness gate (see test_live_freshness_gate below) -- every "current"
# stint in FIX below is dated 2024 or later, all within LIVE_FRESHNESS_MONTHS
# of this date, so it never filters any of these pre-existing fixtures.
FRESH_TODAY = datetime.date(2024, 8, 1)


def _p(player, status, current, hist):
    return {"player": player, "status": status, "current_team": current,
            "career_history": hist}


def _stint(team, years="2020", city="", state="", country=""):
    return {"team": team, "years": years, "city": city, "state": state,
            "country": country}


FIX = [
    # zero-country single-stint rookie (must not crash, counts 0 countries)
    _p("Rookie Zero", "nba_active", "Miami Heat",
       [_stint("Miami Heat", "2025–present", "Miami", "Florida", "USA")]),
    # overseas player with no resolved location at all
    _p("No Loc", "overseas_active", "Mystery FC", [_stint("Mystery FC", "2025")]),
    # two overseas players sharing a non-NBA team + an NBA franchise (via
    # different era names -> must canonicalize and match)
    _p("Sonic Guy", "overseas_active", "Real Madrid",
       [_stint("Seattle SuperSonics", "2005", "Seattle", "Washington", "USA"),
        _stint("Real Madrid", "2024", "Madrid", "", "Spain")]),
    _p("Thunder Guy", "overseas_active", "Real Madrid",
       [_stint("Oklahoma City Thunder", "2015", "Oklahoma City", "Oklahoma", "USA"),
        _stint("Real Madrid", "2024", "Madrid", "", "Spain")]),
    # single-alumnus non-NBA team -> in alltime/current index, NOT in reunions
    _p("Solo Overseas", "overseas_active", "Lonely BC",
       [_stint("Lonely BC", "2024", "Nowhere", "", "Narnia")]),
    # boomerang: A,B,A (non-contiguous) -> flagged
    _p("Boomer", "retired", "A",
       [_stint("A", "2010"), _stint("B", "2011"), _stint("A", "2012")]),
    # contiguous A,A (loan-return already collapsed) -> NOT flagged
    _p("Contig", "retired", "B",
       [_stint("A", "2010"), _stint("A", "2011"), _stint("B", "2012")]),
    # all distinct -> NOT flagged
    _p("Distinct", "retired", "C",
       [_stint("A", "2010"), _stint("B", "2011"), _stint("C", "2012")]),
]


def test_most_well_traveled_zero_country():
    rows = {r["player"]: r for r in b.w_most_well_traveled(FIX)}
    assert rows["No Loc"]["country_count"] == 0
    assert rows["Rookie Zero"]["country_count"] == 1
    print("test_most_well_traveled_zero_country PASS")


def test_boomerang():
    flagged = {r["player"]: r for r in b.w_boomerang_players(FIX)}
    assert "Boomer" in flagged, "A,B,A must be a boomerang"
    assert "Contig" not in flagged, "adjacent A,A must NOT be a boomerang"
    assert "Distinct" not in flagged
    yrs = flagged["Boomer"]["teams"][0]["years"]
    assert yrs == ["2010", "2012"], yrs
    print("test_boomerang PASS")


def test_all_stars_abroad_uses_verified_count_only():
    """all_star_count (CSV-verified) qualifies; a bare all_star mention (the
    Wikipedia-regex field, prone to non-NBA All-Star false positives) does
    NOT — see w_all_stars_abroad's docstring. Retired/NBA-active players,
    even with a count, are excluded (not currently overseas)."""
    fix = [
        {**_p("Verified Star", "overseas_active", "Real Madrid",
              [_stint("Real Madrid", "2024", "Madrid", "", "Spain")]),
         "all_star_count": 4},
        {**_p("Bigger Star", "overseas_active", "Baskonia",
              [_stint("Baskonia", "2024", "Vitoria", "", "Spain")]),
         "all_star_count": 9},
        {**_p("Unverified Mention", "overseas_active", "Partizan",
              [_stint("Partizan", "2024", "Belgrade", "", "Serbia")]),
         "all_star": True},
        {**_p("Retired Star", "retired", "",
              [_stint("Miami Heat", "2010", "Miami", "Florida", "USA")]),
         "all_star_count": 6},
    ]
    rows = b.w_all_stars_abroad(fix, FRESH_TODAY)
    names = [r["player"] for r in rows]
    assert names == ["Bigger Star", "Verified Star"], names  # sorted desc by count
    assert "Unverified Mention" not in names
    assert "Retired Star" not in names
    assert rows[0]["all_star_count"] == 9 and rows[0]["country"] == "Spain"
    print("test_all_stars_abroad_uses_verified_count_only PASS")


def test_reunions_and_single_alumnus():
    reunions = {r["team"]: r for r in b.w_team_reunions(FIX)}
    # Real Madrid has 2 current overseas players -> a reunion
    assert "Real Madrid" in reunions
    # they share an NBA franchise via SuperSonics<->Thunder canonicalization
    pairs = reunions["Real Madrid"]["shared_franchise_pairs"]
    assert pairs and pairs[0]["shared_nba_franchises"] == ["Oklahoma City Thunder"]
    # single-alumnus team is excluded from reunions...
    assert "Lonely BC" not in reunions
    # ...but present in the current-alumni index
    cur = {r["team"]: r["count"] for r in b.w_teams_by_current_nba_alumni(FIX)}
    assert cur.get("Lonely BC") == 1
    assert cur.get("Real Madrid") == 2
    print("test_reunions_and_single_alumnus PASS")


def test_alltime_index_excludes_nba():
    idx = {r["team"]: r["players"] for r in b.w_teams_by_alltime_nba_alumni(FIX)}
    assert "Miami Heat" not in idx          # current NBA team
    assert "Seattle SuperSonics" not in idx  # historical NBA era name
    assert idx.get("Real Madrid") == 2
    print("test_alltime_index_excludes_nba PASS")


def test_countries():
    live = {r["country"]: r["count"] for r in b.w_countries_live_snapshot(FIX, FRESH_TODAY)}
    assert live.get("Spain") == 2   # both Real Madrid players currently in Spain
    allt = {r["country"]: r["players"] for r in b.w_countries_alltime_alumni(FIX)}
    assert allt.get("USA") >= 3
    print("test_countries PASS")


def test_heatmap_coverage():
    ht = b.w_world_tour_heatmap(FIX, {"Madrid||Spain"}, FRESH_TODAY)
    cov = ht["coverage"]
    # 4 overseas players: 2 Madrid (in coords), 1 no-city (No Loc), 1 city not
    # in coords (Solo Overseas: Nowhere||Narnia)
    assert cov["total"] == 4
    assert cov["in_coords"] == 2
    assert cov["missing_no_city"] == 1
    assert cov["missing_city_absent_from_coords"] == 1
    print("test_heatmap_coverage PASS")


def test_live_freshness_gate():
    """The Anthony Bennett case: status stays overseas_active (untouched --
    this is a DISPLAY filter, not a status change), but a closed (non-
    "-present") current-team stint recorded more than LIVE_FRESHNESS_MONTHS
    (11) ago must not appear on a "happening right now" widget. An
    open-ended stint is exempt from the date math entirely, no matter how
    old, since a genuinely still-open stint (no explicit retirement/next
    move recorded) is not stale by definition."""
    today = datetime.date(2026, 7, 29)
    fix = [
        # closed 2024-2025 stint, ~13 months before `today` -- stale
        _p("Stale Player", "overseas_active", "Formosa Dreamers",
           [_stint("Formosa Dreamers", "2024-2025", "Taichung City", "", "Taiwan")]),
        # closed stint from the same season, but recent enough (within 11mo)
        _p("Fresh Closed Player", "overseas_active", "Baskonia",
           [_stint("Baskonia", "2025-2026", "Vitoria", "", "Spain")]),
        # open-ended stint dated far in the past -- never filtered
        _p("Fresh Open Player", "overseas_active", "Old Present Club",
           [_stint("Old Present Club", "2015–present", "Athens", "", "Greece")]),
    ]

    assert b._stint_is_live_fresh(b._current_stint(fix[0]), today) is False
    assert b._stint_is_live_fresh(b._current_stint(fix[1]), today) is True
    assert b._stint_is_live_fresh(b._current_stint(fix[2]), today) is True

    watn = {r["player"] for r in b.w_where_are_they_now(fix, today)}
    assert "Stale Player" not in watn
    assert "Fresh Closed Player" in watn
    assert "Fresh Open Player" in watn

    live_countries = {r["country"]: r["count"] for r in b.w_countries_live_snapshot(fix, today)}
    assert "Taiwan" not in live_countries
    assert live_countries.get("Spain") == 1
    assert live_countries.get("Greece") == 1

    # the filtered player's status is untouched -- still overseas_active,
    # exactly as classify_status computed it; only the widget row is gone
    assert fix[0]["status"] == "overseas_active"
    print("test_live_freshness_gate PASS")


def test_transactions_append_only():
    tmp = Path(tempfile.mkdtemp()) / "transactions.json"
    u.TRANSACTIONS = tmp
    u._append_transactions({"date": "2026-01-01", "team_moves": [
        {"player": "X", "from": "Real Madrid", "to": "Barcelona"}]})
    u._append_transactions({"date": "2026-01-02", "team_moves": []})  # no-op
    u._append_transactions({"date": "2026-01-03", "team_moves": [
        {"player": "Y", "from": "Utah Jazz", "to": "Partizan"}]})
    led = json.loads(tmp.read_text())
    assert len(led["transactions"]) == 2, "must append, not overwrite"
    assert led["transactions"][0]["from_team"] == "Real Madrid"
    assert led["transactions"][1]["date"] == "2026-01-03"

    b.TRANSACTIONS = tmp
    latest = b.w_latest_signings()
    assert latest[0]["player"] == "Y", "newest first"
    print("test_transactions_append_only PASS")


def test_latest_signings_missing_file():
    b.TRANSACTIONS = Path(tempfile.mkdtemp()) / "does_not_exist.json"
    assert b.w_latest_signings() == []
    print("test_latest_signings_missing_file PASS")


# --- Phase 2: team pages -----------------------------------------------------
TEAM_FIX = [
    # Minneapolis-era + LA-era players must land on the SAME Lakers roster
    _p("Old Laker", "retired", "Minneapolis Lakers",
       [_stint("Minneapolis Lakers", "1949-1954", "Minneapolis", "Minnesota", "USA")]),
    _p("New Laker", "nba_active", "Los Angeles Lakers",
       [_stint("Los Angeles Lakers", "2020–present", "Los Angeles", "California", "USA")]),
    # Seattle-era player must land on the Thunder roster (era canonicalization)
    _p("Sonic", "retired", "Seattle SuperSonics",
       [_stint("Seattle SuperSonics", "1995-2000", "Seattle", "Washington", "USA")]),
    # an overseas alum of the Lakers -> active_elsewhere on the Lakers page
    _p("Wandering Laker", "overseas_active", "Real Madrid",
       [_stint("Los Angeles Lakers", "2015", "Los Angeles", "California", "USA"),
        _stint("Real Madrid", "2024", "Madrid", "", "Spain")]),
    # a non-NBA-only career -> appears on NO team page
    _p("Euro Only", "overseas_active", "FC Barcelona",
       [_stint("FC Barcelona", "2024", "Barcelona", "", "Spain")]),
]


def test_team_pages_franchise_membership():
    teams = b.w_team_pages(TEAM_FIX)
    assert set(teams) == set(b.NBA_TEAMS), "exactly the 30 current franchises"
    lal = {r["player"] for r in teams["Los Angeles Lakers"]["roster"]}
    assert "Old Laker" in lal and "New Laker" in lal, "Minneapolis + LA on one roster"
    okc = {r["player"] for r in teams["Oklahoma City Thunder"]["roster"]}
    assert "Sonic" in okc, "Seattle-era player on Thunder roster"
    # a non-NBA-only player is on no roster
    everywhere = {r["player"] for t in teams.values() for r in t["roster"]}
    assert "Euro Only" not in everywhere
    # roster rows carry current/last team + its country (for the Active/Retired
    # team-page tables and their flag column)
    row = next(r for r in teams["Los Angeles Lakers"]["roster"] if r["player"] == "New Laker")
    assert row["current_team"] == "Los Angeles Lakers" and row["current_country"] == "USA"
    wl = next(r for r in teams["Los Angeles Lakers"]["roster"] if r["player"] == "Wandering Laker")
    assert wl["current_team"] == "Real Madrid" and wl["current_country"] == "Spain"
    print("test_team_pages_franchise_membership PASS")


def test_team_pages_active_elsewhere():
    teams = b.w_team_pages(TEAM_FIX)
    ae = {a["player"]: a for a in teams["Los Angeles Lakers"]["active_elsewhere"]}
    # overseas alum currently at Real Madrid -> listed with country
    assert ae["Wandering Laker"]["current_team"] == "Real Madrid"
    assert ae["Wandering Laker"]["country"] == "Spain"
    # a player currently ON the franchise is NOT "active elsewhere"
    assert "New Laker" not in ae, "current NBA player on this team isn't 'elsewhere'"
    # retired alum never appears in active_elsewhere
    assert "Old Laker" not in ae
    print("test_team_pages_active_elsewhere PASS")


def test_franchise_country():
    # nba_active players get their franchise's real country (part-4 fix)
    assert b.franchise_country("Toronto Raptors") == "Canada"
    assert b.franchise_country("Memphis Grizzlies") == "USA"   # not Vancouver-era Canada
    assert b.franchise_country("Los Angeles Lakers") == "USA"
    assert b.franchise_country("Seattle SuperSonics") == "USA"  # by any era name
    print("test_franchise_country PASS")


def test_nba_active_current_country():
    fix = [_p("Raptor", "nba_active", "Toronto Raptors",
              [_stint("Toronto Raptors", "2024–present", "Toronto", "Ontario", "Canada")])]
    teams = b.w_team_pages(fix)
    row = teams["Toronto Raptors"]["roster"][0]
    assert row["current_country"] == "Canada", row
    print("test_nba_active_current_country PASS")


def test_club_pages():
    fix = [
        _p("Euro Guy", "overseas_active", "Baskonia",
           [_stint("Los Angeles Lakers", "2015", "LA", "CA", "USA"),
            _stint("Baskonia", "2024", "Vitoria", "", "Spain")]),
        _p("Retired Euro", "retired", "Baskonia",
           [_stint("Baskonia", "2001-2003", "Vitoria", "", "Spain")]),
    ]
    clubs = b.w_club_pages(fix)
    assert "Los Angeles Lakers" not in clubs, "NBA teams are not clubs"
    bas = clubs["Baskonia"]
    assert bas["country"] == "Spain" and bas["count"] == 2
    players = {r["player"]: r for r in bas["roster"]}
    assert players["Euro Guy"]["years"] == "2024"
    assert players["Retired Euro"]["status"] == "retired"
    print("test_club_pages PASS")


def test_club_pages_group_by_player():
    # a player with two stints at the same club -> ONE row, joined years
    fix = [_p("Two Spell", "overseas_active", "Baskonia",
              [_stint("Baskonia", "2019", "Vitoria", "", "Spain"),
               _stint("Real Madrid", "2020", "Madrid", "", "Spain"),
               _stint("Baskonia", "2002-2004", "Vitoria", "", "Spain")])]
    clubs = b.w_club_pages(fix)
    bas = clubs["Baskonia"]
    assert bas["count"] == 1, "one row per player"
    assert bas["roster"][0]["years"] == "2002-2004, 2019", bas["roster"][0]["years"]


def test_club_location_prefers_located_stint():
    # a location-less stint must NOT blank a club placed by another stint
    fix = [
        _p("A", "overseas_active", "ClubX", [_stint("ClubX", "2020", "", "", "")]),
        _p("B", "retired", "ClubX", [_stint("ClubX", "2018", "Split", "", "Croatia")]),
    ]
    clubs = b.w_club_pages(fix)
    assert clubs["ClubX"]["country"] == "Croatia", clubs["ClubX"]
    print("test_club_pages_group_by_player + location PASS")


def test_compute_related():
    # two players shared between Lakers and a club -> they're related to each other
    fix = [
        _p("P1", "overseas_active", "ClubZ",
           [_stint("Los Angeles Lakers", "2015"), _stint("ClubZ", "2020", "X", "", "Spain")]),
        _p("P2", "overseas_active", "ClubZ",
           [_stint("Los Angeles Lakers", "2016"), _stint("ClubZ", "2021", "X", "", "Spain")]),
    ]
    rel = b.compute_related(fix)
    lakers = rel[("team", "Los Angeles Lakers")]
    # part 3: suggestions are ONLY non-NBA clubs — franchises never surface
    assert any(r["type"] == "club" and r["name"] == "ClubZ" and r["shared"] == 2 for r in lakers), lakers
    assert all(r["type"] == "club" for r in lakers), lakers
    clubz = rel[("club", "ClubZ")]
    assert all(r["type"] == "club" for r in clubz), clubz  # no franchise suggestions on a club
    assert len(lakers) <= 8 and len(clubz) <= 8
    print("test_compute_related PASS")


def test_player_aliases():
    fix = [
        {"player": "Ibo Kutluay", "status": "retired", "career_history": [],
         "aliases": ["Ibrahim Kutluay"]},
        {"player": "Şengün", "status": "nba_active", "career_history": [],
         "display_name": "Alperen Şengün"},
        {"player": "No Alts", "status": "retired", "career_history": []},
    ]
    al = b.w_player_aliases(fix)
    assert al["Ibo Kutluay"] == ["Ibrahim Kutluay"]
    assert "Alperen Şengün" in al["Şengün"]
    assert "No Alts" not in al
    print("test_player_aliases PASS")


def test_club_roster_last_team():
    fix = [_p("Retiree", "retired", "Real Madrid",
              [_stint("Baskonia", "2001", "Vitoria", "", "Spain")])]
    clubs = b.w_club_pages(fix)
    row = clubs["Baskonia"]["roster"][0]
    assert row["last_team"] == "Real Madrid", row
    print("test_club_roster_last_team PASS")


def test_era_gleague_collision():
    # "San Diego Clippers": modern (>=2024) = G-League club; earlier = NBA era
    assert b.nba_franchise_of("San Diego Clippers", 2025) is None
    assert b.nba_franchise_of("San Diego Clippers", 1980) == "LA Clippers"
    assert b.nba_franchise_of("San Diego Clippers") == "LA Clippers"  # no year -> era default
    assert b.is_nba_team("San Diego Clippers", 2025) is False
    assert b.is_nba_team("San Diego Clippers", 1980) is True
    print("test_era_gleague_collision PASS")


def test_collision_team_vs_club():
    fix = [
        _p("Modern GLeague", "overseas_active", "San Diego Clippers",
           [_stint("San Diego Clippers", "2025-present", "San Diego", "California", "USA")]),
        _p("Era Player", "retired", "San Diego Clippers",
           [_stint("San Diego Clippers", "1979-1985", "San Diego", "California", "USA")]),
    ]
    teams = b.w_team_pages(fix)
    lac_players = {r["player"] for r in teams["LA Clippers"]["roster"]}
    assert "Modern GLeague" not in lac_players, "G-League stint must not be on LA Clippers page"
    assert "Era Player" in lac_players, "1979 era stint belongs to LA Clippers"
    clubs = b.w_club_pages(fix)
    assert "San Diego Clippers" in clubs, "modern G-League club exists as a club"
    club_players = {r["player"] for r in clubs["San Diego Clippers"]["roster"]}
    assert club_players == {"Modern GLeague"}, club_players
    print("test_collision_team_vs_club PASS")


def test_sitemap():
    # "Test Player" is NBA-active, so the keep rule (scripts/index_keep.py)
    # keeps him; "Pruned Player" is retired, never an All-Star and not in
    # data/index_keep.json, so his page is noindex and stays out.
    fix = [_p("Test Player", "nba_active", "Boston Celtics",
              [_stint("Boston Celtics", "2000", "Boston", "MA", "USA")]),
           _p("Pruned Player", "retired", "Boston Celtics",
              [_stint("Boston Celtics", "2000", "Boston", "MA", "USA")])]
    xml = b.build_sitemap(fix)
    assert "/player/pruned-player.html" not in xml
    assert xml.startswith("<?xml")
    # Teams and countries are prerendered too, so the sitemap lists those
    # canonical pages rather than the query views.
    assert "/team/atlanta-hawks.html" in xml
    assert "/teams.html?team=" not in xml
    assert "/teams.html?country=" not in xml
    # Players are listed as their PRERENDERED pages, not ?player= URLs: those
    # are the ones that serve their own tags and self-canonical, so they are
    # what should be indexed. Listing both would make them compete.
    assert "/player/test-player.html" in xml
    assert "/index.html?player=" not in xml
    assert "/country/usa.html" in xml
    assert xml.count("<url>") == 2 + 30 + 1 + 1  # index+landing + 30 teams + 1 country + 1 player
    # the address the section is SERVED at, not the GitHub copy of the files
    assert f"{b.SITE_BASE_URL}/" in xml
    assert "github.io" not in xml, "the sitemap is advertising the GitHub copy"
    # The root is listed as the bare directory (index.html's canonical), never
    # as /index.html, and nothing in it is a query URL or the old /career-maps/.
    assert f"<loc>{b.SITE_BASE_URL}/</loc>" in xml
    assert "/index.html<" not in xml
    assert "?" not in xml.split("?>", 1)[1]
    assert "/career-maps/" not in xml
    print("test_sitemap PASS")


def test_sitemap_root_keeps_its_old_lastmod():
    """Renaming the root entry from /index.html to / keeps its stored date
    while index.html's bytes are unchanged, and moves it when they change."""
    real = b.sitemap_urls([])[0]
    assert real == f"{b.SITE_BASE_URL}/"
    h = b.hashlib.sha256((b.ROOT / "index.html").read_bytes()).hexdigest()[:16]
    old_key = f"{b.SITE_BASE_URL}/index.html"
    today = datetime.date(2030, 1, 1)
    out = b.sitemap_lastmod([real], {old_key: [h, "2026-01-02"]}, today)
    assert out[real] == [h, "2026-01-02"], out
    out = b.sitemap_lastmod([real], {old_key: ["different", "2026-01-02"]}, today)
    assert out[real] == [h, "2030-01-01"], out
    print("test_sitemap_root_keeps_its_old_lastmod PASS")


def test_dashboard_team_and_country_links_are_clean():
    """index.html's dashboard links point at the prerendered team/country
    pages (their canonical URLs), and a click still opens teams.html."""
    html = (b.ROOT / "index.html").read_text(encoding="utf-8")
    assert 'href="teams.html?team=' not in html
    assert 'href="teams.html?country=' not in html
    assert 'href="team/${playerSlug(NBA_ERAS[n]||n)}.html" data-dteam=' in html
    assert 'href="country/${playerSlug(n)}.html" data-dcountry=' in html
    assert "'teams.html?team=' + _enc(dt.dataset.dteam)" in html
    assert "'teams.html?country=' + _enc(dt.dataset.dcountry)" in html
    print("test_dashboard_team_and_country_links_are_clean PASS")


def test_every_page_points_at_the_address_it_is_served_from():
    """A canonical naming another domain hands that domain the ranking.

    Every generated page, and the three hand-written ones, must self-canonical
    to hoopsmatic.com/nba-career-map -- the path the live site answers on and
    already canonicalises to. The GitHub Pages copy serves the same files, so
    it now points here too, which is what consolidates the two into one page.
    """
    import re
    root = Path(__file__).resolve().parent.parent
    base = b.SITE_BASE_URL
    assert base.startswith("https://hoopsmatic.com/"), base

    checked = 0
    samples = ["index.html", "quiz.html", "teams.html", "sitemap.xml"]
    for rel in ("player", "team", "country"):
        d = root / rel
        page = next(iter(sorted(d.glob("*.html"))), None)
        if page:
            samples.append(str(page.relative_to(root)))
    for rel in samples:
        path = root / rel
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        assert "jsierrahoopshype.github.io" not in text, \
            f"{rel} still names the GitHub copy"
        if path.suffix == ".html":
            hrefs = re.findall(r'<link rel="canonical" href="([^"]+)"', text)
            assert len(hrefs) == 1, f"{rel} has {len(hrefs)} canonical tags"
            assert hrefs[0].startswith(base), f"{rel}: {hrefs[0]}"
            og = re.findall(r'property="og:url" content="([^"]+)"', text)
            assert og and og[0].startswith(base), f"{rel}: {og}"
        checked += 1
    assert checked >= 6, checked
    print(f"test_every_page_points_at_the_address_it_is_served_from PASS "
          f"({checked} files)")


def test_relocation_timeline():
    teams = b.w_team_pages(TEAM_FIX)
    # never-relocated franchise -> empty timeline (section skipped in UI)
    assert teams["Boston Celtics"]["relocations"] == []
    # relocated franchise -> founding era has null start, present era end null
    okc = teams["Oklahoma City Thunder"]["relocations"]
    assert [e["name"] for e in okc] == ["Seattle SuperSonics", "Oklahoma City Thunder"]
    assert okc[0]["start_year"] is None and okc[0]["end_year"] == 2008
    assert okc[1]["start_year"] == 2008 and okc[1]["end_year"] is None and okc[1]["current"]
    print("test_relocation_timeline PASS")


def test_no_derived_file_is_stale():
    """Every file derived from the career database matches the database.

    This is the check that was missing. After a club-merge round the cards and
    the prerendered pages were regenerated by calling og_cards.py and
    prerender.py directly -- but those are two of the NINE artifacts
    build_dashboard_data.py writes, and the dashboard JSON was not among them.
    The phantom transfers stayed live on the site for a full round with
    transactions.json already clean.

    It compounded: team/*.html is rendered FROM data/team_pages.json, which was
    itself stale, so prerender's byte comparison reported "30 unchanged" while
    comparing against stale input. A green incremental count is only as honest
    as the file it is comparing against.
    """
    import build_dashboard_data as bdd

    players = json.loads(bdd.CAREERS.read_text(encoding="utf-8"))
    stale = bdd.check(players)
    assert not stale, (
        "derived files do not match the career database; run "
        "scripts/build_dashboard_data.py:\n  "
        + "\n  ".join(str(p.relative_to(bdd.ROOT)) for p in stale))
    print(f"test_no_derived_file_is_stale PASS "
          f"({len(bdd.derived_files(players))} files)")


def test_the_dashboard_ledger_agrees_with_the_transaction_log():
    """The widget's rows are the ledger's rows, under the current alias table.

    A club rename that lands in transactions.json but not here is exactly what
    the site showed: a phantom transfer, and a real move labelled with a club
    name that no longer exists.
    """
    import build_dashboard_data as bdd
    from team_normalizer import TeamNormalizer

    n = TeamNormalizer()
    data = json.loads(bdd.OUT.read_text(encoding="utf-8"))
    rows = data.get("latest_signings") or []
    assert rows, "the widget has no rows at all"
    for r in rows:
        a, b = r.get("from_team") or "", r.get("to_team") or ""
        assert n.normalize(a) == a, f"{a!r} is not a canonical club name"
        assert n.normalize(b) == b, f"{b!r} is not a canonical club name"
        assert n.normalize(a) != n.normalize(b), \
            f"phantom transfer on the dashboard: {r}"
    print(f"test_the_dashboard_ledger_agrees_with_the_transaction_log PASS "
          f"({len(rows)} rows)")


if __name__ == "__main__":
    test_no_derived_file_is_stale()
    test_the_dashboard_ledger_agrees_with_the_transaction_log()
    test_most_well_traveled_zero_country()
    test_boomerang()
    test_all_stars_abroad_uses_verified_count_only()
    test_reunions_and_single_alumnus()
    test_alltime_index_excludes_nba()
    test_countries()
    test_heatmap_coverage()
    test_live_freshness_gate()
    test_transactions_append_only()
    test_latest_signings_missing_file()
    test_team_pages_franchise_membership()
    test_team_pages_active_elsewhere()
    test_franchise_country()
    test_nba_active_current_country()
    test_club_pages()
    test_club_pages_group_by_player()
    test_club_location_prefers_located_stint()
    test_compute_related()
    test_player_aliases()
    test_club_roster_last_team()
    test_era_gleague_collision()
    test_collision_team_vs_club()
    test_sitemap()
    test_sitemap_root_keeps_its_old_lastmod()
    test_dashboard_team_and_country_links_are_clean()
    test_every_page_points_at_the_address_it_is_served_from()
    test_relocation_timeline()
    print("\nALL DASHBOARD TESTS PASS")

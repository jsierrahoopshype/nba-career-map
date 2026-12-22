"""Build the consolidated dashboard data layer (Phase 1: data only, no UI).

Reads the existing career database (data/players/nba_players_careers.json) plus
the append-only transaction log (data/logs/transactions.json) and the COORDS
table embedded in index.html, and writes ONE consolidated file
data/dashboard_data.json with one top-level key per dashboard widget.

This is additive and read-only against every existing data file (it only WRITES
data/dashboard_data.json). It runs as the final step of the update workflow so
the dashboard stays fresh after every pipeline run, and is runnable standalone:

    python3 scripts/build_dashboard_data.py            # build + write
    python3 scripts/build_dashboard_data.py --report   # build + write + print samples

"NBA franchise" here means the 30 current NBA teams UNION every historical era
name in the relocation reference table (era_correct_teams.ERA_TABLE) — so
"Seattle SuperSonics", "Syracuse Nationals", "New Orleans Jazz" etc. count as
NBA, not as overseas/other-league clubs. A "non-NBA team" is any team name
outside that set (overseas leagues, G League, ABA, college, defunct minor
leagues). Note: a handful of fully-defunct 1940s-50s BAA/NBA franchises are not
in the reference table and would be treated as non-NBA; they are rare and sort
to the bottom of the ranked widgets.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stint_order  # noqa: E402
from g_league_affiliates import AFFILIATE_PARENT  # noqa: E402
import og_cards
import prerender
import index_keep
from era_correct_teams import ERA_TABLE  # noqa: E402
from era_stints import back_at, joined  # noqa: E402
from rosters import NBA_TEAMS  # noqa: E402
from sync_era_locations import LOC  # noqa: E402  (era-accurate team locations)

ROOT = Path(__file__).resolve().parent.parent
CAREERS = ROOT / "data" / "players" / "nba_players_careers.json"
TEAM_LOCATIONS = ROOT / "data" / "teams" / "team_locations.json"
TRANSACTIONS = ROOT / "data" / "logs" / "transactions.json"
INDEX_HTML = ROOT / "index.html"
OUT = ROOT / "data" / "dashboard_data.json"
TEAM_PAGES_OUT = ROOT / "data" / "team_pages.json"
CLUB_PAGES_OUT = ROOT / "data" / "club_pages.json"
NBA_TEAM_INDEX_OUT = ROOT / "data" / "nba_team_index.json"
PLAYER_ALIASES_OUT = ROOT / "data" / "player_aliases.json"
PLAYER_INDEX_OUT = ROOT / "data" / "player_index.json"  # all names, light homepage search
SITEMAP_OUT = ROOT / "sitemap.xml"
# url -> [content hash, lastmod date] for every sitemap entry. What lets
# <lastmod> mean "this page last changed on" rather than "the pipeline ran on".
SITEMAP_LASTMOD_OUT = ROOT / "data" / "sitemap_lastmod.json"

# Absolute address the site is served from, used here for sitemap.xml. Owned
# by scripts/site_config.py, which the prerendered pages and the share tags read too.
from site_config import SITE_BASE_URL  # noqa: E402

OVERSEAS = "overseas_active"

# --- NBA franchise identity -------------------------------------------------
# era name -> current franchise name; current teams map to themselves.
_ERA_TO_CURRENT: dict[str, str] = {}
for _current, _eras in ERA_TABLE.items():
    for _b, _name in _eras:
        _ERA_TO_CURRENT[_name] = _current
for _t in NBA_TEAMS:
    _ERA_TO_CURRENT.setdefault(_t, _t)

NBA_FRANCHISE_NAMES = set(_ERA_TO_CURRENT)  # all NBA names, any era

# Historical NBA era names that a modern (G League) club has re-used verbatim.
# A stint under such a name whose START year is >= the cutoff is the modern
# club, NOT the NBA era, so it must not be filed under the franchise's history.
# (Only "San Diego Clippers": the LA Clippers' G League affiliate relocated to
# San Diego in 2024 and shares the 1978-1984 NBA era name.)
ERA_COLLISIONS = {"San Diego Clippers": 2024}
_YEAR_PRESENT = 9999  # sentinel for "current" when only a team name is known


def _yr(years) -> int:
    m = re.search(r"\d{4}", str(years or ""))
    return int(m.group()) if m else 0


def _is_modern_collision(team: str, year: int | None) -> bool:
    cut = ERA_COLLISIONS.get(team)
    return cut is not None and year is not None and year >= cut


def is_nba_team(team: str, year: int | None = None) -> bool:
    if _is_modern_collision(team, year):
        return False
    return team in NBA_FRANCHISE_NAMES


def nba_franchise_of(team: str, year: int | None = None) -> str | None:
    """Canonical current franchise for an NBA team name, else None (non-NBA).

    A collision era name (e.g. "San Diego Clippers") resolves to None when the
    stint's year is in the modern G-League club's range, so the G League club is
    never filed under the NBA franchise's history."""
    if _is_modern_collision(team, year):
        return None
    return _ERA_TO_CURRENT.get(team)


# Country of each current NBA franchise's home city. Prefer the era-accurate LOC
# map (correct e.g. Memphis=USA), fall back to the auto-generated team_locations
# for never-relocated franchises (e.g. Toronto=Canada), default USA. Used so
# nba_active players get their franchise's real country (not a hardcoded USA).
_TEAM_LOCATIONS = json.loads(TEAM_LOCATIONS.read_text(encoding="utf-8")) \
    if TEAM_LOCATIONS.exists() else {}
FRANCHISE_COUNTRY: dict[str, str] = {}
for _fr in NBA_TEAMS:
    FRANCHISE_COUNTRY[_fr] = (
        (LOC.get(_fr) or (None, None, None))[2]
        or (_TEAM_LOCATIONS.get(_fr, {}) or {}).get("country")
        or "USA")


def franchise_country(team: str) -> str:
    """Country of an NBA franchise (by any era name), defaulting to USA."""
    return FRANCHISE_COUNTRY.get(nba_franchise_of(team) or "", "USA")


# --- helpers ----------------------------------------------------------------
def _current_stint(player: dict) -> dict | None:
    """The player's own stint matching current_team (most recent match)."""
    ct = player.get("current_team", "")
    match = None
    for s in player.get("career_history", []):
        if s.get("team") == ct:
            match = s
    return match


# --- freshness gate for "happening right now" surfaces ----------------------
# player_status.classify_status()'s 2-year recency fallback is deliberately
# lenient -- it protects genuine contract-gap players (an NBA free agent
# between teams, an overseas player between club seasons) from being wrongly
# retired just because no explicit retirement announcement was found on their
# page. That's the right call for `status` itself, and this does not touch it,
# retirement detection, or any other page -- a filtered player's own player
# page and their former club's roster still show them normally.
#
# But a handful of dashboard surfaces imply "happening right now" (Who's
# Playing In, Where Are They Now, the World Tour Heatmap, Last Stop for
# All-Stars), and for THOSE a player whose current-team stint ended well over
# a year ago with no explicit retirement signal is actively misleading.
# Confirmed case: Anthony Bennett shown "active" in Taiwan (Formosa Dreamers)
# though his own Wikipedia page shows nothing since the 2024-2025 season --
# about 13 months stale as of a 2026-07 run, comfortably inside the 2-year
# status fallback but well past what a "right now" widget should tolerate.
#
# Cutoff: 11 months (the middle of the requested ~10-12 month range). Stint
# `years` strings only carry year granularity ("2024-2025", not a month), so a
# closed (non-open-ended) stint's end is approximated as July 1 of its last
# recorded year -- a single defensible reference point, since most leagues in
# this dataset (NBA, EuroLeague, and most domestic seasons) end their season
# between April and June. An open-ended stint ("...-present" / a trailing
# dash, same detection as player_status.last_active_year) is always fresh,
# never subject to this date math.
LIVE_FRESHNESS_MONTHS = 11


def _months_before(d: datetime.date, months: int) -> datetime.date:
    total = d.year * 12 + (d.month - 1) - months
    y, m = divmod(total, 12)
    return datetime.date(y, m + 1, 1)


def _stint_is_live_fresh(stint: dict | None, today: datetime.date) -> bool:
    """True if `stint` (a player's current_team stint) is fresh enough for a
    "happening right now" widget. No stint at all (current_team doesn't match
    any recorded stint) is treated as not fresh -- there's nothing dated to
    confirm as current."""
    if not stint:
        return False
    years = str(stint.get("years") or "")
    if "present" in years.lower() or re.search(r"[–\-]\s*$", years):
        return True  # open-ended -- always fresh, no date math needed
    found = [int(y) for y in re.findall(r"\d{4}", years)]
    if not found:
        return False  # no parseable year at all -- can't confirm current
    assumed_end = datetime.date(max(found), 7, 1)
    return _months_before(today, LIVE_FRESHNESS_MONTHS) <= assumed_end


def _nat_star(player: dict) -> dict:
    """nationality/all_star/all_star_count for a roster row, sparse — omitted
    (not stored as empty/null) when the source player has none, so today's
    fully-unpopulated fields (the backfill is a separate GitHub Actions run)
    don't bloat every roster row across team_pages.json/club_pages.json with
    placeholders. all_star (year-list/boolean, live-fetched) and
    all_star_count (int, CSV-ingested) are independent — a row can carry
    either, both, or neither."""
    out = {}
    if player.get("nationality"):
        out["nationality"] = player["nationality"]
    if player.get("all_star") is not None:
        out["all_star"] = player["all_star"]
    if player.get("all_star_count") is not None:
        out["all_star_count"] = player["all_star_count"]
    return out


def _distinct_countries(player: dict) -> list[str]:
    out = []
    for s in player.get("career_history", []):
        c = (s.get("country") or "").strip()
        if c and c not in out:
            out.append(c)
    return out


def load_coords_keys() -> set[str]:
    """Extract the key set of the COORDS object literal embedded in index.html.

    index.html is only READ, never modified. getCoords() resolves a stint by
    trying `city|state|country` then `city||country`; a combo is "in COORDS"
    when either key is a literal COORDS entry (the country-level FALLBACK jitter
    is NOT a real coordinate and does not count as coverage).
    """
    if not INDEX_HTML.exists():
        return set()
    text = INDEX_HTML.read_text(encoding="utf-8")
    m = re.search(r"const COORDS\s*=\s*", text)
    if not m:
        return set()
    i = text.index("{", m.end())
    depth, j = 0, i
    while j < len(text):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                break
        j += 1
    obj = json.loads(text[i:j + 1])
    return set(obj.keys())


def _coords_keys(city: str, state: str, country: str) -> tuple[str, str]:
    return (f"{city}|{state or ''}|{country or ''}",
            f"{city}||{country or ''}")


def _rank(counter: dict, key_name: str, val_name: str) -> list[dict]:
    """dict -> list of {key_name, val_name} sorted by value desc then key asc."""
    return [{key_name: k, val_name: v}
            for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))]


# --- widgets ----------------------------------------------------------------
def w_where_are_they_now(players: list, today: datetime.date) -> list[dict]:
    out = []
    for p in players:
        if p.get("status") != OVERSEAS:
            continue
        st = _current_stint(p)
        if not _stint_is_live_fresh(st, today):
            continue
        out.append({"player": p["player"], "current_team": p.get("current_team", ""),
                    "country": (st or {}).get("country", "") if st else "",
                    "last_updated": p.get("last_updated", "")})
    out.sort(key=lambda r: r["player"])
    return out


def w_most_well_traveled(players: list) -> list[dict]:
    rows = []
    for p in players:
        countries = _distinct_countries(p)
        rows.append({"player": p["player"], "country_count": len(countries),
                     "stint_count": len(p.get("career_history", [])),
                     "countries": countries, "status": p.get("status", "")})
    rows.sort(key=lambda r: (-r["country_count"], -r["stint_count"], r["player"]))
    return rows[:50]


def w_teams_by_alltime_nba_alumni(players: list) -> list[dict]:
    counts: dict[str, int] = {}
    for p in players:
        seen = set()
        for s in p.get("career_history", []):
            t = s.get("team", "")
            if not t or is_nba_team(t, _yr(s.get("years"))) or t in seen:
                continue
            seen.add(t)
            counts[t] = counts.get(t, 0) + 1
    return _rank(counts, "team", "players")


def w_teams_by_current_nba_alumni(players: list) -> list[dict]:
    teams: dict[str, list] = {}
    for p in players:
        if p.get("status") != OVERSEAS:
            continue
        t = p.get("current_team", "")
        if not t or is_nba_team(t, _YEAR_PRESENT):
            continue
        teams.setdefault(t, []).append(p["player"])
    return [{"team": t, "count": len(ps), "players": sorted(ps)}
            for t, ps in sorted(teams.items(), key=lambda kv: (-len(kv[1]), kv[0]))]


def w_countries_live_snapshot(players: list, today: datetime.date) -> list[dict]:
    counts: dict[str, int] = {}
    for p in players:
        if p.get("status") != OVERSEAS:
            continue
        st = _current_stint(p)
        if not _stint_is_live_fresh(st, today):
            continue
        c = (st or {}).get("country", "").strip() if st else ""
        if c:
            counts[c] = counts.get(c, 0) + 1
    return _rank(counts, "country", "count")


def w_countries_alltime_alumni(players: list) -> list[dict]:
    counts: dict[str, int] = {}
    for p in players:
        for c in _distinct_countries(p):
            counts[c] = counts.get(c, 0) + 1
    return _rank(counts, "country", "players")


def w_team_reunions(players: list) -> list[dict]:
    # current non-NBA team -> list of (player, {current NBA franchises}, latest
    # stint-start-year that player logged AT this specific club)
    teams: dict[str, list] = {}
    for p in players:
        if p.get("status") != OVERSEAS:
            continue
        t = p.get("current_team", "")
        if not t or is_nba_team(t, _YEAR_PRESENT):
            continue
        franchises = set()
        for s in p.get("career_history", []):
            fr = nba_franchise_of(s.get("team", ""), _yr(s.get("years")))
            if fr:
                franchises.add(fr)
        stint_year = max((_yr(s.get("years")) for s in p.get("career_history", [])
                           if s.get("team") == t), default=0)
        teams.setdefault(t, []).append((p["player"], franchises, stint_year))

    out = []
    for t, members in sorted(teams.items()):
        if len(members) < 2:
            continue
        pairs = []
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                shared = sorted(members[i][1] & members[j][1])
                if shared:
                    pairs.append({"players": [members[i][0], members[j][0]],
                                  "shared_nba_franchises": shared,
                                  "latest_stint_year": max(members[i][2], members[j][2])})
        latest_stint_year = max((pr["latest_stint_year"] for pr in pairs),
                                 default=max(m[2] for m in members))
        out.append({"team": t,
                    "players": sorted(m[0] for m in members),
                    "shared_franchise_pairs": pairs,
                    "latest_stint_year": latest_stint_year})
    out.sort(key=lambda r: (-r["latest_stint_year"], -len(r["players"]), r["team"]))
    return out


def w_boomerang_players(players: list) -> list[dict]:
    out = []
    for p in players:
        hist = p.get("career_history", [])
        # collapse consecutive runs of the same team; a team appearing in 2+
        # separate runs means the player left and came back (non-contiguous).
        runs = []  # (team, [years...])
        been: set = set()
        for s in joined(hist):   # a franchise changing its name is not a return
            t = back_at(s, been) or s["team"]
            if t == "New Orleans/Oklahoma City Hornets":
                t = "New Orleans Hornets"
            if runs and runs[-1][0] == t:
                runs[-1][1].append(s.get("years", ""))
            else:
                runs.append((t, [s.get("years", "")]))
        run_counts: dict[str, int] = {}
        for t, _ in runs:
            run_counts[t] = run_counts.get(t, 0) + 1
        boomerangs = []
        for t, n in run_counts.items():
            if t and n >= 2:
                spans = [s["years"] for s in joined(hist) if t in s["teams"] or (t == "New Orleans Hornets" and
                         "New Orleans/Oklahoma City Hornets" in s["teams"])]
                boomerangs.append({"team": t, "stints": n, "years": spans})
        if boomerangs:
            out.append({"player": p["player"],
                        "teams": sorted(boomerangs, key=lambda b: (-b["stints"], b["team"]))})
    out.sort(key=lambda r: (-max(b["stints"] for b in r["teams"]), r["player"]))
    return out


def w_all_stars_abroad(players: list, today: datetime.date) -> list[dict]:
    """Former NBA All-Stars currently playing overseas, ranked by selection count.

    Deliberately keys ONLY on all_star_count (the CSV-ingested, exact-match-
    verified field from ingest_allstar_counts.py) and NOT on the separate
    all_star field. all_star is parsed from a Wikipedia highlights-field regex
    that matches any "All-Star" substring regardless of league — in practice
    it also fires on G League / EuroLeague / NBL / other domestic-league
    All-Star mentions, so it flags plenty of players (e.g. Aaron Harrison,
    Xavier Cooks, Cedi Osman) who were never actually NBA All-Stars. Using it
    here would put visibly-wrong names in a feature whose entire premise is
    "genuine former NBA All-Star" — all_star_count's regex requires the exact
    "All-Star (N)" pattern against a real HoopsHype awards export, so it
    doesn't have that false-positive class.
    """
    out = []
    for p in players:
        if p.get("status") != OVERSEAS:
            continue
        count = p.get("all_star_count")
        if count is None:
            continue
        st = _current_stint(p)
        if not _stint_is_live_fresh(st, today):
            continue
        out.append({"player": p["player"], "all_star_count": count,
                    "current_team": p.get("current_team", ""),
                    "country": (st or {}).get("country", "")})
    out.sort(key=lambda r: (-r["all_star_count"], r["player"]))
    return out


def w_world_tour_heatmap(players: list, coords_keys: set[str], today: datetime.date) -> dict:
    rows, no_city, city_not_in_coords = [], 0, 0
    missing_combos: dict[str, int] = {}
    for p in players:
        if p.get("status") != OVERSEAS:
            continue
        st = _current_stint(p)
        if not _stint_is_live_fresh(st, today):
            continue
        st = st or {}
        city = (st.get("city") or "").strip()
        state = (st.get("state") or "").strip()
        country = (st.get("country") or "").strip()
        k1, k2 = _coords_keys(city, state, country)
        in_coords = bool(city) and (k1 in coords_keys or k2 in coords_keys)
        if not in_coords:
            if not city:
                no_city += 1
            else:
                city_not_in_coords += 1
                missing_combos[k1] = missing_combos.get(k1, 0) + 1
        rows.append({"player": p["player"], "current_team": p.get("current_team", ""),
                     "city": city, "state": state, "country": country,
                     "in_coords": in_coords, "last_updated": p.get("last_updated", "")})
    missing = no_city + city_not_in_coords
    return {"players": rows,
            "coverage": {"total": len(rows), "in_coords": len(rows) - missing,
                         "missing_from_coords": missing,
                         "missing_no_city": no_city,
                         "missing_city_absent_from_coords": city_not_in_coords,
                         "distinct_missing_combos": len(missing_combos)}}


def w_latest_signings() -> list[dict]:
    if not TRANSACTIONS.exists():
        return []
    data = json.loads(TRANSACTIONS.read_text(encoding="utf-8"))
    txns = data.get("transactions", []) if isinstance(data, dict) else data
    # append-only, chronological; most recent 50 (newest first)
    return list(reversed(txns[-50:]))


def _relocation_timeline(franchise: str) -> list[dict]:
    """Name/city history for a franchise, from the relocation reference table.

    Returns [] for franchises that never relocated/renamed (single era). Each
    entry is {name, start_year, end_year, current}: start_year is null for the
    founding era (the reference table records relocation boundaries, not
    founding years, so we do not invent one); end_year is the next boundary, or
    null for the present-day name.
    """
    eras = ERA_TABLE.get(franchise)
    if not eras or len(eras) < 2:
        return []
    out = []
    for i, (boundary, name) in enumerate(eras):
        start = None if boundary == 0 else boundary
        end = eras[i + 1][0] if i + 1 < len(eras) else None
        out.append({"name": name, "start_year": start, "end_year": end,
                    "current": end is None})
    return out


def compute_related(players: list, max_suggestions: int = 8) -> dict:
    """For every franchise and club, the up-to-N entities sharing the most alumni
    with it, back-filled with the largest clubs from the same country.

    Returns {(type, name): [{type, name, shared}, ...]} where type is "team"
    (franchise page) or "club" (club page). Computed here (data layer) so the
    frontend just renders links.
    """
    from collections import defaultdict
    membership: dict = defaultdict(set)     # entity -> set(players)
    country_of: dict = {}                   # entity -> country
    co: dict = defaultdict(int)             # (entityA, entityB) sorted -> shared players

    for p in players:
        ents = set()
        for s in p.get("career_history", []):
            team = s.get("team", "")
            if not team:
                continue
            fr = nba_franchise_of(team, _yr(s.get("years")))
            if fr:
                e = ("team", fr)
                country_of[e] = FRANCHISE_COUNTRY.get(fr, "USA")
            else:
                e = ("club", team)
                if not country_of.get(e):
                    country_of[e] = (s.get("country") or "").strip()
            ents.add(e)
        for e in ents:
            membership[e].add(p["player"])
        el = sorted(ents)
        for i in range(len(el)):
            for j in range(i + 1, len(el)):
                co[(el[i], el[j])] += 1

    size = {e: len(ps) for e, ps in membership.items()}
    neighbors: dict = defaultdict(list)
    for (a, b), cnt in co.items():
        neighbors[a].append((b, cnt))
        neighbors[b].append((a, cnt))

    # largest clubs per country, for back-fill
    clubs_by_country: dict = defaultdict(list)
    for e in membership:
        if e[0] == "club":
            clubs_by_country[country_of.get(e, "")].append(e)
    for c in clubs_by_country.values():
        c.sort(key=lambda e: (-size[e], e[1]))

    related: dict = {}
    for e in membership:
        # Suggest only non-NBA clubs — for BOTH franchise and club pages. Every
        # player in the DB is an NBA alumnus, so franchises always dominate
        # shared-alumni counts and would swamp the list; the interesting signal
        # is which CLUBS this entity's alumni also played for.
        picks, seen = [], {e}
        club_nbrs = [(nb, cnt) for nb, cnt in neighbors.get(e, []) if nb[0] == "club"]
        for nb, cnt in sorted(club_nbrs, key=lambda x: (-x[1], -size.get(x[0], 0), x[0][1])):
            if nb in seen:
                continue
            picks.append({"type": nb[0], "name": nb[1], "shared": cnt})
            seen.add(nb)
            if len(picks) >= max_suggestions:
                break
        if len(picks) < max_suggestions:
            for nb in clubs_by_country.get(country_of.get(e, ""), []):
                if nb in seen:
                    continue
                picks.append({"type": nb[0], "name": nb[1], "shared": 0})
                seen.add(nb)
                if len(picks) >= max_suggestions:
                    break
        related[e] = picks
    return related


def w_team_pages(players: list, related: dict | None = None) -> dict:
    """Per-franchise alumni rosters for the 30 current NBA teams.

    A player belongs to a franchise's roster if ANY of their stints was under
    that franchise (any era name) — reusing nba_franchise_of so the Lakers page
    includes Minneapolis-era players, the Thunder page includes Seattle-era
    players, etc. One roster row per stint (its own years span); a player with
    two separate stints for the franchise appears twice.
    """
    teams: dict[str, dict] = {}
    for fr in sorted(NBA_TEAMS):
        teams[fr] = {"franchise": fr,
                     "relocations": _relocation_timeline(fr),
                     "roster": [], "active_elsewhere": []}

    # active_elsewhere is deduped per (franchise, player); track seen alumni
    seen_active: dict[str, set] = {fr: set() for fr in teams}
    for p in players:
        status = p.get("status", "")
        ct = p.get("current_team", "")
        cs = _current_stint(p) or {}
        # country of the player's current/last team (where they are now for
        # active players; their final club for retired players). NBA-active
        # players get their franchise's real country (Toronto -> Canada).
        cur_country = (franchise_country(ct) if status == "nba_active"
                       else cs.get("country", ""))
        for s in joined(p.get("career_history", [])):
            fr = nba_franchise_of(s["team"], _yr(s["years"]))
            if fr is None:
                continue
            teams[fr]["roster"].append({
                "player": p["player"],
                "years": s.get("years", ""),
                "stint_team": " / ".join(s["teams"]),
                "status": status,
                "current_team": ct,
                "current_country": cur_country,
                **_nat_star(p),
            })
            # "currently active elsewhere": alum still playing, not on this
            # franchise right now (current_team is not one of its era names).
            if status in ("nba_active", OVERSEAS) and nba_franchise_of(ct, _YEAR_PRESENT) != fr:
                if p["player"] not in seen_active[fr]:
                    seen_active[fr].add(p["player"])
                    teams[fr]["active_elsewhere"].append({
                        "player": p["player"], "status": status,
                        "current_team": ct,
                        "country": cs.get("country", "") if status == OVERSEAS
                        else franchise_country(ct),
                        **_nat_star(p),
                    })

    for fr, t in teams.items():
        t["roster"].sort(key=lambda r: (r["player"], r["years"]))
        t["active_elsewhere"].sort(key=lambda r: r["player"])
        t["roster_count"] = len(t["roster"])
        t["alumni_count"] = len({r["player"] for r in t["roster"]})
        if related is not None:
            t["related"] = related.get(("team", fr), [])
    return teams


# Cap per-club all-time roster to keep club_pages.json bounded. The largest club
# (~300 stints) is well under this, so no club is currently truncated; the cap
# is only a safety valve. Truncated clubs are flagged with "truncated": true.
CLUB_ROSTER_CAP = 500


def _join_years(spans: list) -> str:
    # Same canonical rule as career_history itself: start ascending, then END
    # ascending, so a bare "2019" precedes a "2019-2021" it starts alongside.
    return ", ".join(s for s in sorted(spans, key=stint_order.year_span_key) if s)


def _year_start(years: str) -> int:
    m = re.search(r"\d{4}", str(years or ""))
    return int(m.group()) if m else 0


def w_club_pages(players: list, related: dict | None = None) -> dict:
    """All-time NBA-alumni roster for every non-NBA club (overseas / G League /
    ABA / college / etc.). club name -> {location, roster:[{player,years,status}],
    count}. ONE row per player, their year-spans at the club comma-joined
    (Carlos Delfino once with "2002-2004, 2019", not two rows)."""
    clubs: dict[str, dict] = {}
    for p in players:
        status = p.get("status", "")
        for s in p.get("career_history", []):
            team = s.get("team", "")
            if not team or is_nba_team(team, _yr(s.get("years"))):
                continue  # modern G-League "San Diego Clippers" falls through as a club
            c = clubs.setdefault(team, {"club": team, "city": "", "state": "",
                                        "country": "", "_by": {}})
            # club location: first stint that carries a country wins (so a
            # location-less stint never blanks a club that is placed elsewhere)
            if not c["country"] and (s.get("country") or "").strip():
                c["city"], c["state"], c["country"] = \
                    s.get("city", ""), s.get("state", ""), s.get("country", "")
            g = c["_by"].setdefault(p["player"], {"player": p["player"], "status": status,
                                                  "last_team": p.get("current_team", ""), "spans": [],
                                                  **_nat_star(p)})
            g["spans"].append(s.get("years", ""))

    for c in clubs.values():
        roster = []
        for g in c["_by"].values():
            roster.append({"player": g["player"], "years": _join_years(g["spans"]),
                           "status": g["status"], "last_team": g["last_team"],
                           **{k: g[k] for k in ("nationality", "all_star", "all_star_count") if k in g}})
        roster.sort(key=lambda r: r["player"])
        del c["_by"]
        c["count"] = len(roster)
        if len(roster) > CLUB_ROSTER_CAP:
            roster = roster[:CLUB_ROSTER_CAP]
            c["truncated"] = True
        c["roster"] = roster
        if related is not None:
            c["related"] = related.get(("club", c["club"]), [])
    return clubs


def w_player_aliases(players: list) -> dict:
    """Canonical player name -> alternate strings (aliases + a differing
    display_name), for alias-aware search. Only players with an alt are listed."""
    out: dict[str, list] = {}
    for p in players:
        name = p.get("player", "")
        if not name:
            continue
        alts = set(p.get("aliases") or [])
        dn = p.get("display_name")
        if dn and dn != name:
            alts.add(dn)
        alts.discard(name)
        if alts:
            out[name] = sorted(alts)
    return out


def sitemap_urls(players: list) -> list:
    """Every URL the sitemap lists: team pages + player pages + country pages."""
    # The map's root, not /index.html: index.html canonicals to the bare
    # directory, so that is the URL to list (sitemap_lastmod() still hashes
    # index.html for it).
    urls = [f"{SITE_BASE_URL}/"]
    urls += [f"{SITE_BASE_URL}/teams.html"]
    urls += [prerender.team_url(fr) for fr in sorted(NBA_TEAMS)]
    countries = sorted({(s.get("country") or "").strip()
                        for p in players for s in p.get("career_history", [])
                        if (s.get("country") or "").strip()})
    urls += [prerender.country_url(c) for c in countries]
    # Player URLs are the PRERENDERED pages, not ?player=. Those are the ones
    # that serve their own title/description/OG tags, and each self-canonicals,
    # so they are what should be indexed. The ?player= URLs keep working for
    # every existing share link; index.html points their canonical here.
    #
    # Only the player pages that stay in Google (scripts/index_keep.py): a
    # pruned page carries "noindex, follow" and is left out here, so the
    # sitemap never advertises a page that asks not to be indexed.
    names = sorted({p["player"] for p in players
                    if str(p.get("player") or "").strip()
                    and index_keep.is_indexed(p, prerender.player_url(p["player"]))})
    urls += [prerender.player_url(n) for n in names]
    return urls


def sitemap_lastmod(urls: list, prev: dict, today: datetime.date) -> dict:
    """url -> [hash, date]. The date moves only when the page's bytes change.

    Each URL maps to the file served for it (the part after SITE_BASE_URL), and
    the file on disk is hashed. Same hash as last run -> keep the stored date;
    new or different -> today. So a daily run that rewrites nothing leaves
    every <lastmod> where it was, and one player's new signing moves only
    that player's.
    """
    out = {}
    for u in urls:
        rel = u[len(SITE_BASE_URL) + 1:] or "index.html"
        try:
            h = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()[:16]
        except OSError:
            h = ""
        old = prev.get(u)
        if old is None and rel == "index.html":
            # The root used to be listed as .../index.html: carry its date over.
            old = prev.get(f"{SITE_BASE_URL}/index.html")
        out[u] = old if old and old[0] == h else [h, today.isoformat()]
    return out


def build_sitemap(players: list, lastmod: dict | None = None) -> str:
    """XML sitemap, with a <lastmod> on every URL that has one in `lastmod`."""
    def entry(u):
        if lastmod and u in lastmod:
            return f"  <url><loc>{u}</loc><lastmod>{lastmod[u][1]}</lastmod></url>"
        return f"  <url><loc>{u}</loc></url>"
    body = "\n".join(entry(u) for u in sitemap_urls(players))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"{body}\n</urlset>\n")


def sitemap_files(players: list, today: datetime.date | None = None) -> dict:
    """sitemap.xml and its lastmod state, as bytes.

    Hashes the pages ON DISK, so it has to run after prerender has written
    them (main() does); run before, it would date this run's changes a day
    late.
    """
    if today is None:
        # UTC, so the date does not depend on the runner's timezone.
        today = datetime.datetime.now(datetime.timezone.utc).date()
    try:
        prev = json.loads(SITEMAP_LASTMOD_OUT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        prev = {}
    lastmod = sitemap_lastmod(sitemap_urls(players), prev, today)
    # One entry per line keeps the daily diff to the pages that changed.
    state = "{\n" + ",\n".join(
        f"{json.dumps(u)}: {json.dumps(v)}" for u, v in lastmod.items()) + "\n}\n"
    return {SITEMAP_OUT: build_sitemap(players, lastmod).encode(),
            SITEMAP_LASTMOD_OUT: state.encode()}


def build(players: list | None = None, today: datetime.date | None = None) -> dict:
    if players is None:
        players = json.loads(CAREERS.read_text(encoding="utf-8"))
    if today is None:
        today = datetime.date.today()
    coords_keys = load_coords_keys()
    return {
        "generated_from": "data/players/nba_players_careers.json",
        "player_count": len(players),
        "where_are_they_now": w_where_are_they_now(players, today),
        "most_well_traveled": w_most_well_traveled(players),
        "teams_by_alltime_nba_alumni": w_teams_by_alltime_nba_alumni(players),
        "teams_by_current_nba_alumni": w_teams_by_current_nba_alumni(players),
        "countries_live_snapshot": w_countries_live_snapshot(players, today),
        "countries_alltime_alumni": w_countries_alltime_alumni(players),
        "team_reunions": w_team_reunions(players),
        "boomerang_players": w_boomerang_players(players),
        "all_stars_abroad": w_all_stars_abroad(players, today),
        "world_tour_heatmap": w_world_tour_heatmap(players, coords_keys, today),
        "latest_signings": w_latest_signings(),
    }


def derived_files(players: list) -> dict:
    """Every file this script derives from the career database, as bytes.

    Built in one place and returned rather than written, so --check can compare
    them against what is on disk without a second, subtly different code path.
    Anything added here is automatically covered by the staleness check.
    """
    def js(obj, indent=2):
        return (json.dumps(obj, ensure_ascii=False, indent=indent) + "\n").encode()

    related = compute_related(players)
    team_pages = {"generated_from": "data/players/nba_players_careers.json",
                  "teams": w_team_pages(players, related)}
    club_pages = {"generated_from": "data/players/nba_players_careers.json",
                  "clubs": w_club_pages(players, related)}
    names = sorted(p["player"] for p in players
                   if str(p.get("player") or "").strip())
    return {
        OUT: js(build(players)),
        TEAM_PAGES_OUT: js(team_pages),
        CLUB_PAGES_OUT: js(club_pages),
        NBA_TEAM_INDEX_OUT: js(
            {"franchises": sorted(NBA_TEAMS), "eras": _ERA_TO_CURRENT,
             "collisions": ERA_COLLISIONS,
             # G League club -> its NBA parent, so index.html can keep a parent
             # club ahead of its own affiliate when both stints start in the
             # same year. Curated (see g_league_affiliates), not name-matched.
             "affiliates": dict(sorted(AFFILIATE_PARENT.items()))}),
        PLAYER_ALIASES_OUT: js(w_player_aliases(players)),
        PLAYER_INDEX_OUT: js(names, indent=0),
        **sitemap_files(players),
    }


def check(players: list) -> list:
    """Paths whose contents on disk differ from what the data says they are."""
    stale = []
    for path, body in derived_files(players).items():
        try:
            same = path.read_bytes() == body
        except OSError:
            same = False
        if not same:
            stale.append(path)
    return stale


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true",
                    help="print a top-10-ish sample of each widget after writing")
    ap.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 if any derived file is stale")
    args = ap.parse_args()

    players = json.loads(CAREERS.read_text(encoding="utf-8"))

    if args.check:
        stale = check(players)
        for path in stale:
            print(f"STALE  {path.relative_to(ROOT)}")
        print(f"{len(stale)} of {len(derived_files(players))} derived files "
              f"are stale")
        raise SystemExit(1 if stale else 0)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    files = derived_files(players)
    # The sitemap is written last, after the pages it dates (see sitemap_files).
    for path in (SITEMAP_OUT, SITEMAP_LASTMOD_OUT):
        files.pop(path)
    for path, body in files.items():
        path.write_bytes(body)
        print(f"wrote {path.relative_to(ROOT)}  ({len(body):,} bytes)")
    team_pages = json.loads(TEAM_PAGES_OUT.read_text(encoding="utf-8"))
    data = json.loads(OUT.read_text(encoding="utf-8"))

    # Prerendered player pages: real HTML per player so crawlers see each
    # player's own title/description/OG tags instead of the app shell's. Runs
    # here so it stays current with every pipeline run, and rewrites only the
    # players whose page bytes actually changed.
    # Per-player OG cards first: prerender reads the card directory to decide
    # whether a page points at its own image or the shared one.
    try:
        cards = og_cards.write_all(players)
        print(f"wrote assets/og/player/  ({cards['total']} cards: "
              f"{cards['written']} written, {cards['unchanged']} unchanged, "
              f"{cards['removed']} removed, {cards['with_face']} with a portrait)")
    except Exception as exc:  # noqa: BLE001
        # Cards are an enhancement: a failure here must not cost the data build.
        print(f"  [og_cards] skipped ({exc}); pages fall back to the shared image")

    for label, stats in (("player/", prerender.write_all(players)),
                         ("team/", prerender.write_all_teams(team_pages["teams"])),
                         ("country/", prerender.write_all_countries(players))):
        print(f"wrote {label}  ({stats['total']} pages: {stats['written']} written, "
              f"{stats['unchanged']} unchanged, {stats['removed']} removed)")

    for path, body in sitemap_files(players).items():
        path.write_bytes(body)
        print(f"wrote {path.relative_to(ROOT)}  ({len(body):,} bytes)")

    if args.report:
        _report(data)


def _report(data: dict) -> None:
    def head(title, rows, n=10):
        print(f"\n=== {title}  (total {len(rows)}) ===")
        for r in rows[:n]:
            print("  ", json.dumps(r, ensure_ascii=False))

    head("1. where_are_they_now", data["where_are_they_now"])
    head("2. most_well_traveled", data["most_well_traveled"])
    head("3. teams_by_alltime_nba_alumni", data["teams_by_alltime_nba_alumni"])
    head("4. teams_by_current_nba_alumni", data["teams_by_current_nba_alumni"])
    head("5. countries_live_snapshot", data["countries_live_snapshot"])
    head("6. countries_alltime_alumni", data["countries_alltime_alumni"])
    head("7. team_reunions", data["team_reunions"])
    head("8. boomerang_players", data["boomerang_players"])
    head("8b. all_stars_abroad", data["all_stars_abroad"])
    ht = data["world_tour_heatmap"]
    print(f"\n=== 9. world_tour_heatmap  (total {ht['coverage']['total']}) ===")
    print("   coverage:", json.dumps(ht["coverage"]))
    for r in ht["players"][:10]:
        print("  ", json.dumps(r, ensure_ascii=False))
    head("10. latest_signings", data["latest_signings"])


if __name__ == "__main__":
    main()

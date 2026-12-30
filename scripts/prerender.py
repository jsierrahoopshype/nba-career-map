"""Generate a real HTML file per player, with SEO tags baked into the markup.

The site is one 345 KB HTML file that renders everything client-side, so the
served markup for every ?player= URL is identical: same title, same
description, same OG image. Crawlers read the served HTML, not the rendered
DOM, so the per-player titles the app sets at runtime are invisible to them.
These files fix that by existing before the crawler arrives.

WHY THESE PAGES DO NOT CLONE THE APP SHELL. The obvious design -- serve the
same app with a prerendered head and let the JS take over -- costs 345 KB per
player, which is 1.8 GB across 5,179 of them. Splitting the app into external
assets first would be a large refactor of a working file. So each page is
instead a real, self-contained career summary: the head tags, the player's
full stop-by-stop table as actual HTML, and a link into the interactive map.
That reads better to a crawler than a redirect stub (it has content, not just
tags) and it is honest for a human who lands on it.

It also keeps the canonical story straight. These pages are canonical for
players and are what sitemap.xml lists; a page that instantly bounced the
visitor elsewhere could not be. The ?player= URLs keep working exactly as
before -- every existing share link and internal app link still resolves --
and index.html rewrites its canonical to the matching static page when it
boots with ?player=, so the two do not compete as duplicates.

Output is deterministic and written only when the bytes change, so a daily
pipeline run rewrites the handful of players whose data actually moved rather
than all 5,179.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import quote

# This module is imported by build_dashboard_data.py and by the tests, both of
# which put scripts/ on the path first -- but not by everything that might, so
# the sibling imports below get their own guarantee.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import player_urls  # noqa: E402
from names import normkey  # noqa: E402
from player_status import NBA_ACTIVE, OVERSEAS_ACTIVE  # noqa: E402
import index_keep  # noqa: E402
from era_correct_teams import ERA_TABLE  # noqa: E402
from era_stints import back_at, joined  # noqa: E402
from stint_order import OPEN_END, bounds  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PLAYER_DIR = ROOT / "player"
TEAM_DIR = ROOT / "team"
COUNTRY_DIR = ROOT / "country"

# A country page lists the clubs played in, not every player: the USA alone has
# 5,068 players against 647 clubs, so the club list is the bounded, readable
# one. The real player total is still stated.
COUNTRY_CLUB_CAP = 250

# scripts/site_config.py owns this now -- it used to be written out here, in
# og_tags.py and in build_dashboard_data.py, and three copies of an address is
# how one of them ends up pointing at the wrong domain.
from site_config import SITE_BASE_URL  # noqa: E402
OG_IMAGE = f"{SITE_BASE_URL}/assets/og-career-map.png"
# Per-player cards (scripts/og_cards.py) exist for the shared-heavy slice of
# players. A page uses its own card when one has been generated and the shared
# career-map image otherwise, so a missing card is a fallback, never a 404.
CARD_DIR = ROOT / "assets" / "og" / "player"
OG_IMAGE_ALT = ("NBA career paths drawn as red arcs across a map of the United "
                "States, with NBA team logos at each stop")

# Search engines truncate a description around here; the lede is built to fit.
DESC_MAX = 160


def slug(name: str) -> str:
    """'Nikola Jokić' -> 'nikola-jokic'. Stable, lowercase, ASCII-only."""
    s = "".join(c for c in unicodedata.normalize("NFKD", name or "")
                if not unicodedata.combining(c))
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower()
    return s or "player"


def player_url(name: str) -> str:
    return f"{SITE_BASE_URL}/player/{slug(name)}.html"


def team_url(name: str) -> str:
    return f"{SITE_BASE_URL}/team/{slug(name)}.html"


def country_url(name: str) -> str:
    return f"{SITE_BASE_URL}/country/{slug(name)}.html"


# --- the Wikipedia link -----------------------------------------------------
# sameAs tells a crawler "this page and that page are about the same person", so
# it is the one field on these pages that can actively assert something false.
# For 39 records the stored article is a namesake's -- David Duke the Klansman,
# Jack White the guitarist, Ace Bailey the ice hockey player -- and publishing
# it would have Google believe the page is about them. Two files decide it, both
# read lazily:
#
#   player_url_overrides.json   the curated article, verified against Wikidata.
#                               When a player has one, it IS the link, whatever
#                               the career record still says.
#   bio_needs_review.json       `wikipedia_url_wrong_person`: the records known
#                               to point at a namesake. No override yet means no
#                               article we can stand behind, so the page gets NO
#                               sameAs rather than a wrong one. Silence is a
#                               missing field; a wrong sameAs is a false claim.
#
# A player drops off that list as soon as his curated article is written, so
# this suppression lifts by itself as the repairs land.
REVIEW_FILE = ROOT / "data" / "players" / "bio_needs_review.json"
_WRONG_PERSON: frozenset | None = None


def _wrong_person_names() -> frozenset:
    """Names whose stored article is a namesake's, plus their normalized keys.

    A missing or unreadable review file means no suppression -- the same
    tolerance the rest of this module shows its inputs. It cannot publish a
    wrong link on its own: every URL it lets through is one the career database
    already holds.
    """
    global _WRONG_PERSON
    if _WRONG_PERSON is None:
        try:
            doc = json.loads(REVIEW_FILE.read_text(encoding="utf-8"))
            rows = doc.get("wikipedia_url_wrong_person") or []
        except (OSError, ValueError, AttributeError):
            rows = []
        names = set()
        for row in rows:
            name = row.get("player") if isinstance(row, dict) else None
            if name:
                names.add(name)
                names.add(normkey(name))
        _WRONG_PERSON = frozenset(names)
    return _WRONG_PERSON


def wikipedia_link(player: dict) -> str:
    """The article sameAs may name, or "" when there is none to stand behind."""
    keys = [k for k in (player.get("player"), player.get("display_name")) if k]
    for key in keys:
        url = player_urls.override_url(key)
        if url:
            return url
    suspect = _wrong_person_names()
    for key in keys:
        if key in suspect or normkey(key) in suspect:
            return ""
    return (player.get("wikipedia_url") or "").strip()


# --- birth and death: deliberately absent -----------------------------------
# Nothing here reads them. data/players/player_bio.json (written by
# scripts/fetch_bio_wikidata.py) is kept and kept current, but it belongs to a
# separate section of the site, not to the Career Map: these pages publish no
# birth or death facts, visibly or in their structured data, so this build has
# no reason to open the file at all.


def person_jsonld(player: dict) -> str:
    """A schema.org Person for the player page.

    Who the page is about, where it lives, and the two facts the Career Map
    itself holds: the player's nationality and his Wikipedia article -- the
    latter only when it is his, see wikipedia_link.

    NO BIRTH OR DEATH FACTS. birthDate, birthPlace, deathDate and deathPlace
    were published here and have been removed: that data is for a separate
    section of the site, and a Career Map page is not where it belongs. The
    source file (data/players/player_bio.json) and the workflow that keeps it
    current are untouched -- this build simply does not read them.
    """
    name = player.get("display_name") or player.get("player") or ""
    key = player.get("player") or name
    data = {"@context": "https://schema.org", "@type": "Person",
            "name": name, "url": player_url(key)}
    if (player.get("nationality") or "").strip():
        data["nationality"] = player["nationality"]
    link = wikipedia_link(player)
    if link:
        data["sameAs"] = link
    # A "</script>" inside a JSON string would end the block early; escaping
    # the angle brackets is the standard fix and keeps the JSON valid.
    body = (json.dumps(data, ensure_ascii=False, indent=None)
            .replace("<", "\\u003c").replace(">", "\\u003e"))
    return f'<script type="application/ld+json">{body}</script>'


# --- internal links from a career row --------------------------------------
# The same destinations teams.html sends a click to, in the same URL forms:
# a franchise and a country have a prerendered page and get it, a club and a
# city have none and keep their query URL on teams.html. Franchise and era
# names are read from data/nba_team_index.json (the file stint_order.py reads
# for the same reason) rather than re-derived here, so there is one source of
# truth and no import cycle with build_dashboard_data, which writes it.
TEAM_INDEX = ROOT / "data" / "nba_team_index.json"
_TEAM_IDX: dict | None = None


def _team_index() -> dict:
    """{eras, franchises, collisions}, read once, on first use.

    Lazily rather than at import: build_dashboard_data imports this module at
    the top and writes nba_team_index.json part-way through its run, so a
    module-level read would see the previous run's file.
    """
    global _TEAM_IDX
    if _TEAM_IDX is None:
        try:
            _TEAM_IDX = json.loads(TEAM_INDEX.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _TEAM_IDX = {}
    return _TEAM_IDX


def _start_year(years) -> int | None:
    m = re.search(r"\d{4}", str(years or ""))
    return int(m.group()) if m else None


def franchise_of(team: str, years=None) -> str | None:
    """Current NBA franchise for a stint's team name, or None for a club.

    A collision era name (the modern San Diego Clippers re-using the Clippers'
    1978-84 name) resolves to None from its cutoff year on, so a G League
    stint never links to the NBA franchise's page.
    """
    idx = _team_index()
    cut = (idx.get("collisions") or {}).get(team)
    year = _start_year(years)
    if cut is not None and year is not None and year >= cut:
        return None
    if team in set(idx.get("franchises") or ()):
        return team
    return (idx.get("eras") or {}).get(team)


def team_href(team: str, years=None, depth: str = "..") -> str:
    fr = franchise_of(team, years)
    if fr:
        return f"{depth}/team/{slug(fr)}.html"
    return f"{depth}/teams.html?club={quote(team)}"


def city_href(city: str, country: str = "", depth: str = "..") -> str:
    # city AND country: Valencia, Spain and Valencia, Venezuela are two places
    # (see teams.html's cityHref, which builds the same URL).
    q = f"{depth}/teams.html?city={quote(city)}"
    return q + (f"&country={quote(country)}" if country else "")


def country_href(country: str, depth: str = "..") -> str:
    return f"{depth}/country/{slug(country)}.html"


def link(href: str, text: str) -> str:
    return f'<a class="link" href="{esc(href)}">{esc(text)}</a>'


def esc(text) -> str:
    return (str(text if text is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _countries(hist: list) -> list[str]:
    return list(dict.fromkeys((s.get("country") or "").strip()
                              for s in hist if (s.get("country") or "").strip()))


def _clubs(hist: list) -> list[str]:
    """The teams of a career, in order. One NBA franchise is one entry however
    many names it had: "Seattle SuperSonics / Oklahoma City Thunder"."""
    names: dict[str, list] = {}
    for s in hist:
        t = (s.get("team") or "").strip()
        if t:
            group = names.setdefault(franchise_of(t, s.get("years")) or t, [])
            if t not in group:
                group.append(t)
    return [" / ".join(g) for g in names.values()]


def build_description(player: dict) -> str:
    """A description that names the player's actual teams and countries.

    Generic copy would defeat the point of the exercise, so this always states
    the real counts and names real clubs, trimming club names off the end until
    it fits in DESC_MAX rather than cutting a sentence mid-word.
    """
    name = player.get("display_name") or player.get("player") or ""
    hist = player.get("career_history", []) or []
    clubs, countries = _clubs(hist), _countries(hist)
    current = (player.get("current_team") or "").strip()

    if not clubs:
        return (f"{name}'s NBA career path on the HoopsMatic Career Map: every "
                f"team, city and country, mapped stop by stop.")[:DESC_MAX]

    where = (f"{len(clubs)} clubs" if len(clubs) != 1 else "one club")
    # "4 clubs in USA" reads wrong; a handful of country names want an article.
    _article = {"USA", "UK", "United Kingdom", "Netherlands", "Philippines",
                "Dominican Republic", "Czech Republic", "United Arab Emirates"}
    if len(countries) > 1:
        span = f" in {len(countries)} countries"
    elif countries:
        one = countries[0]
        span = f" in the {one}" if one in _article else f" in {one}"
    else:
        span = ""
    # current_team holds the LAST club for a player who is not active, so "now
    # with Detroit Pistons" would be wrong for someone who finished in 1977.
    # Tense and tail follow is_active() -- the same test as the page's "Current
    # team" / "Last team" label, so the two can never disagree.
    retired = not is_active(player)
    verb = "played for" if retired else "has played for"
    head = f"{name} {verb} {where}{span}"
    if not current:
        tail = "."
    else:
        tail = f", last with {current}." if retired else f", now with {current}."
    # The current club is named in the tail, so keep it out of the list or it
    # appears twice ("... Minnesota Timberwolves, now with Minnesota
    # Timberwolves").
    listable = [c for c in clubs if c != current] if current else clubs

    # Name as many clubs as the length budget allows, trimming from the end.
    for n in range(min(4, len(listable)), 0, -1):
        named = ", ".join(listable[:n])
        more = " and more" if len(listable) > n else ""
        out = f"{head}: {named}{more}{tail}"
        if len(out) <= DESC_MAX:
            return out
    out = head + tail
    return out if len(out) <= DESC_MAX else out[:DESC_MAX - 1].rstrip(" ,") + "."


def build_title(player: dict) -> str:
    """Head title aimed at "<player> teams" / "teams played for" searches.

    Tense follows is_active(), the same rule as the description and the
    "Current team" / "Last team" label.
    """
    name = player.get("display_name") or player.get("player") or ""
    verb = "has played for" if is_active(player) else "played for"
    return f"{name} teams: every team he {verb}, in order | HoopsMatic"


# Above this many clubs the meta description names the first META_LIST_HEAD and
# counts the rest ("and 4 more"), so a 15-stop journeyman stays readable.
META_LIST_MAX = 8
META_LIST_HEAD = 6


def _college(player: dict) -> str:
    """First college as stored, without its years: "Arizona State (2007–2009)"
    -> "Arizona State". Multi-school values are "*A (..) *B (..)" lists; the
    first one is where the path starts."""
    raw = (player.get("college") or "").strip()
    parts = [x.strip() for x in raw.split("*") if x.strip()]
    first = parts[0] if parts else ""
    return re.sub(r"\s*\([^)]*\)", "", first).strip(" ,;")


def _join(items: list[str]) -> str:
    """"A", "A and B", "A, B and C" (house style: no serial comma)."""
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def build_meta_description(player: dict) -> str:
    """The <meta name="description"> / og:description for a player page.

    Built from stored data only: the clubs in career order (era-accurate names
    as the database holds them), the count, and the start and end of the path.
    Head tags only -- the visible lede stays build_description(), so the page
    itself shows nothing new.

    When a college is stored the sentence closes "from <college> to <last
    team>". Without one there is no "from ... to ..." at all, just "Every stop
    on one map." Birth place is deliberately NOT used: person_jsonld()
    documents that birth facts were taken off Career Map pages.
    """
    name = player.get("display_name") or player.get("player") or ""
    hist = player.get("career_history", []) or []
    clubs = _clubs(hist)
    if not clubs:
        return build_description(player)

    verb = "has played for" if is_active(player) else "played for"
    count = f"{len(clubs)} teams" if len(clubs) != 1 else "one team"
    if len(clubs) > META_LIST_MAX:
        rest = len(clubs) - META_LIST_HEAD
        listed = ", ".join(clubs[:META_LIST_HEAD]) + f" and {rest} more"
    else:
        listed = _join(clubs)
    out = f"{name} {verb} {count}: {listed}."

    # current_team is the last club for a retired player, so "to" reads right
    # in both tenses.
    end = (player.get("current_team") or "").strip() or clubs[-1]
    start = _college(player)
    if start and start != end:
        out += f" Every stop on one map, from {start} to {end}."
    else:
        out += " Every stop on one map."
    return out


def _shell(*, title: str, desc: str, canon: str, og_type: str, h1: str,
           lede: str, extra: str, app_href: str, cta: str, pre_cta: str = "",
           image: str | None = None, image_alt: str | None = None,
           depth: str = "..", head_extra: str = "", tail: str = "",
           robots: str = "", body_extra: str = "") -> str:
    """The markup every prerendered page shares: head tags, header, lede, CTA.

    One shell rather than three templates -- the whole point of these pages is
    the head block, and three copies of it would drift.
    """
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
{robots}<!-- Generated by scripts/prerender.py from the career database. Do not edit by
     hand: the next pipeline run overwrites it. -->
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{esc(canon)}">
<meta property="og:type" content="{og_type}">
<meta property="og:site_name" content="NBA Career Map">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{esc(canon)}">
<meta property="og:image" content="{esc(image or OG_IMAGE)}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{esc(image_alt or OG_IMAGE_ALT)}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(desc)}">
<meta name="twitter:image" content="{esc(image or OG_IMAGE)}">
<meta name="twitter:image:alt" content="{esc(image_alt or OG_IMAGE_ALT)}">
<link rel="stylesheet" href="{depth}/assets/fonts/web/fonts.css">
<link rel="stylesheet" href="{depth}/assets/prerender.css">
{head_extra}</head>
<body>
<header class="ph"><div class="ph-inner">
<a class="brand" href="{depth}/index.html">NBA Career Map</a>
<nav class="nav"><a href="{depth}/index.html">Map</a><a href="{depth}/teams.html">Teams</a><a href="{depth}/quiz.html">Quiz</a></nav>
</div></header>
<main>
<h1>{esc(h1)}</h1>
<p class="lede">{esc(lede)}</p>
{body_extra}{pre_cta}<p class="cta"><a class="btn" href="{esc(app_href)}">{esc(cta)}</a></p>
{extra}
<p class="foot"><a href="{depth}/index.html">Every NBA player's career, mapped</a> ·
<a href="{depth}/teams.html">Browse by team</a></p>
</main>
{tail}</body>
</html>
"""


def player_card(name: str) -> tuple[str, str]:
    """(image_url, alt) for a player: their own card, else the shared image."""
    if (CARD_DIR / f"{slug(name)}.png").exists():
        return (f"{SITE_BASE_URL}/assets/og/player/{slug(name)}.png",
                f"{name}'s NBA career path drawn as red arcs across a world map, "
                f"with a marker at every club he has played for")
    return OG_IMAGE, OG_IMAGE_ALT


# --- era-accurate team names --------------------------------------------------
# The database splits a stint at a franchise rename (scripts/era_stints.py), so
# this only matters for a record that has not been through it. era_names()
# reads the same ERA_TABLE scripts/era_correct_teams.py applies to the data and
# names every era the stint covered, in order. A stint inside one era (nearly
# all of them) comes back as the single name it already has.
def era_names(team: str, years) -> list[str]:
    table = ERA_TABLE.get(team or "")
    start, end = bounds(years)
    if not table or start == OPEN_END:
        return [team]
    # A stint "1996-1999" covers the seasons that START 1996, 1997 and 1998;
    # an open-ended one covers every era from its start on.
    last = OPEN_END if end == OPEN_END else max(start, end - 1)
    names = []
    for i, (boundary, era) in enumerate(table):
        nxt = table[i + 1][0] if i + 1 < len(table) else OPEN_END + 1
        if boundary <= last and nxt > start:      # era overlaps the stint
            if not names or names[-1] != era:
                names.append(era)
    return names or [team]


def _career_row(s: dict) -> str:
    """One career stop, with every entity in it linked to its own page.

    A crawler that can only reach a player page from the sitemap gets nothing
    from it beyond that player; linked out, each page feeds the club, city and
    country pages it names. The cells themselves are unchanged -- same text,
    same order -- so the page reads as it did.
    """
    team = (s.get("team") or "").strip()
    city = (s.get("city") or "").strip()
    country = (s.get("country") or "").strip()
    href = team_href(team, s.get("years")) if team else ""
    team_cell = " / ".join(link(href, n) for n in era_names(team, s.get("years"))) \
        if team else ""
    city_cell = link(city_href(city, country), city) if city else ""
    country_cell = link(country_href(country), country) if country else ""
    return ("<tr>"
            f"<td class=\"yr\">{esc(s.get('years'))}</td>"
            f"<td class=\"wrap\">{team_cell}</td>"
            f"<td>{city_cell}</td>"
            f"<td>{country_cell}</td>"
            "</tr>")


def is_active(player: dict) -> bool:
    """Active per the pipeline's player status: NBA-active or active overseas.

    The single rule behind both the "Current team" / "Last team" label and the
    "now with" / "last with" tail of the description.
    """
    return (player.get("status") or "") in (NBA_ACTIVE, OVERSEAS_ACTIVE)


def team_label(player: dict) -> str:
    """"Current team" for an active player, whatever his latest stint looks
    like (a bare "2026" included); "Last team" for everyone else.

    current_team holds the LAST club for anyone no longer playing, so the value
    is right either way -- it is the label that has to follow the status.
    """
    return "Current team" if is_active(player) else "Last team"


# --- kept pages: the career in words ----------------------------------------
# Pages that stay in Google (index_keep.is_indexed) carry, above the stop
# table, one or two sentences built from the data the page and the map already
# show -- stops, years, teams, cities, countries, All-Star count -- plus the
# map's "Shared paths" list. Eight phrasings for the opening sentence (four for
# a one-stop career) and several for the second, picked by a stable hash of
# the player's name, so neighbouring pages do not read as one template. No
# birth, death, college or draft facts: those are not on these pages.

_COUNTRY_ARTICLE = {"USA", "UK", "United Kingdom", "Netherlands", "Philippines",
                    "Dominican Republic", "Czech Republic",
                    "United Arab Emirates"}


def _pick(name: str, salt: str, n: int) -> int:
    h = hashlib.sha256(f"{salt}:{name}".encode("utf-8")).hexdigest()
    return int(h[:8], 16) % n


def _in_country(c: str) -> str:
    return f"in the {c}" if c in _COUNTRY_ARTICLE else f"in {c}"


def _the(name: str, team: str, years) -> str:
    """NBA franchises take "the" (the Utah Jazz); clubs read better bare."""
    return f"the {name}" if franchise_of(team, years) else name


_SMALL = ("zero", "one", "two", "three", "four", "five", "six", "seven",
          "eight", "nine")


def _num(n: int) -> str:
    """AP style: one through nine in words, 10 and up in figures."""
    return _SMALL[n] if 0 <= n < 10 else str(n)


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{_num(n)} {one}" if n == 1 else f"{_num(n)} {many or one + 's'}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def career_facts(player: dict) -> dict | None:
    hist = player.get("career_history") or []
    if not hist:
        return None
    first, last = hist[0], hist[-1]
    # "stops" are places on the map; stays put a stint cut at a rename back
    # together, so a franchise changing its name is neither a move nor a return.
    stays = joined(hist)
    spans = [bounds(s.get("years")) for s in stays]
    starts = [a for a, _ in spans if a != OPEN_END]
    ends = [b for _, b in spans if b != OPEN_END]
    open_ended = any(b == OPEN_END for a, b in spans if a != OPEN_END)
    start = min(starts) if starts else None
    end = None if open_ended else (max(ends) if ends else None)
    teams = _clubs(hist)
    been: set = set()
    returns = []
    for s in stays:
        t = back_at(s, been)
        if t and t not in [r[0] for r in returns]:
            returns.append((t, s["years"], bounds(s["years"])[0]))
    nba = {franchise_of(s.get("team") or "", s.get("years")) for s in hist}
    nba.discard(None)
    clubs = {(s.get("team") or "").strip() for s in hist
             if s.get("team") and not franchise_of(s["team"], s.get("years"))}
    # Longest closed stay, by its year span. Open-ended stints are left out:
    # how long they last is not in the data.
    closed = [(b - a, i) for i, (a, b) in enumerate(spans)
              if a != OPEN_END and b != OPEN_END and b > a]
    longest = stays[max(closed)[1]] if closed and len(stays) >= 3 else None
    cities = list(dict.fromkeys((s.get("city") or "").strip()
                                for s in hist if (s.get("city") or "").strip()))
    try:
        stars = int(player.get("all_star_count") or 0)
    except (TypeError, ValueError):
        stars = 0
    fn = era_names(first.get("team") or "", first.get("years"))[0]
    ln = era_names(last.get("team") or "", last.get("years"))[-1]
    return {
        "name": player.get("display_name") or player.get("player") or "",
        "active": is_active(player), "stops": len(hist),
        "moves": len(stays) - 1, "teams": teams,
        "countries": _countries(hist), "cities": cities,
        "start": start, "end": end,
        "first": _the(fn, first.get("team") or "", first.get("years")),
        "first_years": first.get("years") or "",
        "first_city": (first.get("city") or "").strip(),
        "last": _the(ln, last.get("team") or "", last.get("years")),
        "last_years": last.get("years") or "",
        "last_city": (last.get("city") or "").strip(),
        "returns": returns, "nba": len(nba), "clubs": len(clubs),
        "longest": longest, "stars": stars,
    }


def _span_words(f: dict) -> str:
    if f["start"] is None:
        return ""
    if f["end"] is None:
        return f"since {f['start']}" if f["active"] else f"from {f['start']}"
    if f["end"] == f["start"]:
        return f"in {f['start']}"
    return f"between {f['start']} and {f['end']}"


def _where(f: dict) -> str:
    cs = f["countries"]
    if len(cs) == 1:
        return _in_country(cs[0])
    if len(cs) > 1:
        return f"in {_num(len(cs))} countries"
    return ""


def _opening(f: dict) -> str:
    """Sentence one: the shape of the career."""
    n, a = f["name"], f["active"]
    span = _span_words(f)
    where = _where(f)
    if f["stops"] == 1:
        city = f" in {f['first_city']}" if f["first_city"] else ""
        options = [
            f"{n} {'has spent' if a else 'spent'} every season on record with "
            f"{f['first']}{city}"
            + (f", {span}".replace("between ", "from ").replace(" and ", " to ")
               if span else "") + ".",
            f"One team, one city: {n} {'has played' if a else 'played'} only "
            f"for {f['first']} ({f['first_years']}).",
            f"{n}'s map {'has' if a else 'had'} a single stop"
            f"{' so far' if a else ''}: {f['first']}"
            + (f", starting in {f['start']}" if f["start"] else "") + ".",
            f"Every year of {n}'s career on record "
            f"{'belongs' if a else 'belonged'} to {f['first']}"
            + (f", based in {f['first_city']}" if f["first_city"] else "") + ".",
        ]
        return options[_pick(n, "one", len(options))]

    teams = _plural(len(f["teams"]), "team")
    stops = _plural(f["stops"], "stop")
    end_txt = "the present" if f["end"] is None else str(f["end"])
    cities = _plural(len(f["cities"]), "city", "cities")
    moves = f["moves"]
    options = [
        f"{n}'s career {'runs' if a else 'ran'} from {f['start']} to {end_txt}: "
        f"{stops} with {teams}, "
        + (f"opening and {'still' if a else 'closing'} with {f['first']}."
           if f["first"] == f["last"] else
           f"opening with {f['first']} and "
           f"{'now at' if a else 'closing with'} {f['last']}."),
        f"{n}'s path starts {'in ' + f['first_city'] + ' ' if f['first_city'] else ''}"
        f"with {f['first']} and {'currently ends' if a else 'ends'} "
        f"{'in ' + f['last_city'] + ' ' if f['last_city'] else ''}"
        f"with {f['last']}, {_plural(moves, 'move')} later.",
        f"{n} {'has suited up' if a else 'suited up'} for {teams}"
        f"{' ' + where if where else ''}{' ' + span if span else ''}, "
        f"beginning with {f['first']}.",
        f"On {n}'s map, stop one was {f['first']} ({f['first_years']}) and "
        f"stop {_num(f['stops'])} "
        f"{'is' if a else 'was'} {f['last']} ({f['last_years']}).",
        f"Counting every stint, {n}'s map has {stops} in {cities}"
        f"{' ' + where if where else ''}{', ' + span if span else ''}.",
        f"From {f['first']} to {f['last']}, {n} "
        f"{'has changed' if a else 'changed'} teams "
        f"{'once' if moves == 1 else ('twice' if moves == 2 else _num(moves) + ' times')}"
        f"{' ' + span if span else ''}.",
        f"{n} began with {f['first']}{' in ' + str(f['start']) if f['start'] else ''}, "
        f"and the {'latest' if a else 'final'} stop "
        f"{'is' if a else 'was'} {f['last']}"
        f"{' in ' + f['last_city'] if f['last_city'] else ''}.",
        f"{_cap(teams)} and "
        f"{_plural(len(f['countries']) or 1, 'country', 'countries')}: "
        f"{n}'s career {'covers' if a else 'covered'} "
        f"{(str(f['start']) + '–' + ('present' if f['end'] is None else str(f['end']))) if f['start'] else 'every stop on record'}, "
        f"{'now with' if a else 'ending with'} {f['last']}.",
    ]
    if not moves:   # one team that changed name or city: nothing about moving
        options = [options[i] for i in (0, 2, 4, 7)]
    return options[_pick(n, "open", len(options))]


def _second(f: dict, similar: list | None = None) -> str:
    """Sentence two: one more fact the data holds, when there is one."""
    n = f["name"]
    k = f["stars"]
    if k:
        options = [
            f"The record includes {_plural(k, 'NBA All-Star selection')}.",
            f"Along the way came {_plural(k, 'All-Star selection')}.",
            f"That run includes {_plural(k, 'trip')} to the NBA All-Star Game.",
        ]
        return options[_pick(n, "star", len(options))]
    options = []
    if f["returns"]:
        t, yrs, y0 = f["returns"][0]
        if len(f["returns"]) == 1:
            nm = _the(era_names(t, yrs)[0], t, yrs)
            options.append(f"{n} went back to {nm} for a second stint"
                           f"{' in ' + str(y0) if y0 != OPEN_END else ''}.")
        else:
            names = [_the(era_names(t, y)[0], t, y) for t, y, _ in f["returns"][:3]]
            options.append(f"{n} had more than one stint with {_join(names)}.")
    if len(f["countries"]) > 1:
        shown = f["countries"][:5]
        more = len(f["countries"]) - len(shown)
        listed = (", ".join(shown) + f" and {_num(more)} more") if more \
            else _join(shown)
        options.append(f"The countries on the map: {listed}.")
    if f["nba"] and f["clubs"]:
        options.append(f"That covers {_plural(f['nba'], 'NBA franchise')} and "
                       f"{_plural(f['clubs'], 'other club')}.")
    if f["longest"]:
        s = f["longest"]
        t = s["team"].strip()
        nm = _the(" / ".join(s["teams"]), t, s["years"])
        options.append(f"The longest stay was with {nm}, {s.get('years')}.")
    sim = [x[0] if isinstance(x, (list, tuple)) else x for x in (similar or [])]
    if len(sim) >= 2:
        options.append(f"{_cap(_plural(len(sim), 'player'))} on the map share part "
                       f"of that path, starting with {sim[0]} and {sim[1]}.")
    if not options:
        return ""
    return options[_pick(n, "two", len(options))]


def career_summary(player: dict, similar: list | None = None) -> str:
    f = career_facts(player)
    if not f:
        return ""
    return " ".join(x for x in (_opening(f), _second(f, similar)) if x)


def glance(player: dict) -> str:
    """The map's own stat boxes (Teams, Countries, Stops) plus the span."""
    f = career_facts(player)
    if not f:
        return ""
    span = ""
    if f["start"]:
        span = f"{f['start']}–present" if f["end"] is None else (
            str(f["start"]) if f["end"] == f["start"] else f"{f['start']}–{f['end']}")
    items = [("Stops", f["stops"]), ("Teams", len(f["teams"])),
             ("Countries", len(f["countries"]) or 1)]
    if span:
        items.append(("Span", span))
    if f["stars"]:
        items.append(("All-Star", f"{f['stars']}x"))
    return ('<dl class="facts glance">'
            + "".join(f"<dt>{k}</dt><dd>{esc(v)}</dd>" for k, v in items)
            + "</dl>")


# --- shared paths -------------------------------------------------------------
# A port of index.html's getSimilar(): other players ranked by (a) shared exact
# teams, double when the stints overlap in time, then (b) shared non-NBA
# countries, then (c) years of career overlap. Up to 8. The map shows this
# list after JavaScript runs; the kept pages carry it in the HTML.
SHARED_MAX = 8


def _interval(s: dict):
    nums = [int(x) for x in re.findall(r"\d{4}", str(s.get("years") or ""))]
    if not nums:
        return None
    end = 9999 if re.search(r"present", str(s.get("years") or ""), re.I) \
        else (nums[1] if len(nums) > 1 else nums[0])
    return (nums[0], end)


def _overlaps(a, b) -> bool:
    return bool(a) and bool(b) and a[0] <= b[1] and b[0] <= a[1]


def _sort_name(name: str) -> tuple:
    plain = "".join(c for c in unicodedata.normalize("NFKD", name)
                    if not unicodedata.combining(c))
    return (plain.casefold(), name)


class _SharedIndex:
    def __init__(self, players: list):
        eras = _team_index().get("eras") or {}
        self.is_nba = lambda team: bool(eras.get(team))
        self.data = {}
        self.by_team, self.by_country = {}, {}
        for p in players:
            name = str(p.get("player") or "").strip()
            hist = p.get("career_history") or []
            if not name or not hist:
                continue
            self.data[name] = hist
            for s in hist:
                self.by_team.setdefault(s.get("team"), set()).add(name)
                if s.get("country") and not self.is_nba(s.get("team")):
                    self.by_country.setdefault(s["country"], set()).add(name)

    def similar(self, name: str) -> list[str]:
        career = self.data.get(name)
        if not career:
            return []
        my_teams, my_countries = {}, set()
        my_min, my_max = 9999, 0
        for s in career:
            iv = _interval(s)
            my_teams.setdefault(s.get("team"), []).append(iv)
            if iv:
                my_min = min(my_min, iv[0])
                my_max = max(my_max, iv[0] if iv[1] == 9999 else iv[1])
            if s.get("country") and not self.is_nba(s.get("team")):
                my_countries.add(s["country"])
        cands = set()
        for t in my_teams:
            cands |= self.by_team.get(t, set())
        for c in my_countries:
            cands |= self.by_country.get(c, set())
        cands.discard(name)
        scored = []
        for q in cands:
            a, q_min, q_max = 0, 9999, 0
            q_countries, shared_seen = set(), set()
            for s in self.data[q]:
                iv = _interval(s)
                if iv:
                    q_min = min(q_min, iv[0])
                    q_max = max(q_max, iv[0] if iv[1] == 9999 else iv[1])
                if s.get("country") and not self.is_nba(s.get("team")):
                    q_countries.add(s["country"])
            # by stay: a shared SuperSonics/Thunder spell is one shared team
            for s in joined(self.data[q]):
                if shared_seen.isdisjoint(s["teams"]) and \
                        any(t in my_teams for t in s["teams"]):
                    a += 2 if any(_overlaps(mi, _interval(x)) for x in s["pieces"]
                                  for mi in my_teams.get(x.get("team"), ())) else 1
                    shared_seen.update(s["teams"])
            b = len(q_countries & my_countries)
            if a > 0 or b > 0:
                c = max(0, min(my_max, q_max) - max(my_min, q_min))
                scored.append((-a, -b, -c, _sort_name(q), q))
        scored.sort()
        return [x[-1] for x in scored[:SHARED_MAX]]

    def with_notes(self, name: str) -> list[tuple[str, str]]:
        """similar(), each with what the two careers share: the other
        player's stint at a shared team (marked when the years overlap), or,
        with no shared team, the countries both played in."""
        career = self.data.get(name) or []
        mine = {}
        my_countries = set()
        for s in career:
            mine.setdefault(s.get("team"), []).append(_interval(s))
            if s.get("country") and not self.is_nba(s.get("team")):
                my_countries.add(s["country"])
        out = []
        for q in self.similar(name):
            notes, seen = [], set()
            for s in joined(self.data[q]):
                t = s["team"]
                if not any(n in mine for n in s["teams"]) or not seen.isdisjoint(s["teams"]):
                    continue
                seen.update(s["teams"])
                together = any(_overlaps(mi, _interval(x)) for x in s["pieces"]
                               for mi in mine.get(x.get("team"), ()))
                nm = _the(" / ".join(s["teams"]), t, s["years"])
                yrs = f" ({s.get('years')})" if s.get("years") else ""
                notes.append((f"teammates with {nm}" if together
                              else f"also played for {nm}") + yrs)
            if notes:
                note = "; ".join(notes[:2])
            else:
                both = [c for c in dict.fromkeys(
                    s.get("country") for s in self.data[q]
                    if s.get("country") and not self.is_nba(s.get("team")))
                    if c in my_countries]
                note = "also played in " + _join(both[:3]) if both else ""
            out.append((q, note))
        return out


def shared_paths_html(name: str, similar: list) -> str:
    """The map's "Shared paths" list. Items are names, or (name, note)."""
    if not similar:
        return ""
    items = []
    for x in similar:
        q, note = (x if isinstance(x, (list, tuple)) else (x, ""))
        a = f'<a class="link" href="{esc(slug(q))}.html">{esc(q)}</a>'
        items.append(f"<li>{a}{': ' + esc(note) if note else ''}</li>")
    return ('<section class="shared"><h2>Shared paths</h2>\n'
            f'<p>Players whose careers cross {esc(name)}\'s, ranked by shared '
            f'teams, then shared countries, then overlapping years:</p>\n'
            f'<ul class="shared-list">{"".join(items)}</ul></section>\n')


def more_links(player: dict) -> str:
    """Links on to the franchise and country pages this career passes
    through, in career order (up to four of each)."""
    hist = player.get("career_history") or []
    frs = list(dict.fromkeys(f for f in (franchise_of(s.get("team") or "", s.get("years"))
                                         for s in hist) if f))[:4]
    cs = _countries(hist)[:4]
    parts = [link(f"../team/{slug(f)}.html",
                  f"every player who has played for the {f}") for f in frs]
    parts += [link(country_href(c), f"NBA players {_in_country(c)}") for c in cs]
    if not parts:
        return ""
    return f'<p class="more">More on this path: {_join(parts)}.</p>\n'


ROBOTS_NOINDEX = '<meta name="robots" content="noindex, follow">\n'


def render(player: dict, indexed: bool | None = None,
           similar: list[str] | None = None) -> str:
    """One player page.

    indexed: whether the page stays in Google (index_keep.is_indexed). None
    asks the keep rule. A kept page gets the career in words, the map's stat
    boxes and its shared paths; a pruned page is the same page as before with
    one robots "noindex, follow" in its head, still linked and still working.
    similar: the shared-paths list (write_all computes it across every
    player); None leaves the section out.
    """
    name = player.get("display_name") or player.get("player") or ""
    key = player.get("player") or name
    hist = player.get("career_history", []) or []
    if indexed is None:
        indexed = index_keep.is_indexed(player, player_url(key))

    if hist:
        rows = "\n".join(_career_row(s) for s in hist)
        table = ('<div class="table-wrap"><table class="ct">'
                 '<thead><tr><th>Years</th><th>Team</th>'
                 '<th>City</th><th>Country</th></tr></thead>\n'
                 f"<tbody>\n{rows}\n</tbody></table></div>")
    else:
        table = '<p class="empty">No career history on record yet.</p>'

    facts = []
    for label, val in (("Position", player.get("position")),
                       ("Nationality", player.get("nationality")),
                       (team_label(player), player.get("current_team"))):
        if val:
            facts.append(f"<dt>{label}</dt><dd>{esc(val)}</dd>")
    dl = f'<dl class="facts">{"".join(facts)}</dl>' if facts else ""

    story = ""
    if indexed:
        summary = career_summary(player, similar)
        story = ((f'<p class="story">{esc(summary)}</p>\n' if summary else "")
                 + (glance(player) + "\n" if hist else ""))
        if hist:
            table = '<h2>Every stop, in order</h2>\n' + table
        table += "\n" + shared_paths_html(name, similar or []) + more_links(player)

    img, alt = player_card(name)
    return _shell(
        title=build_title(player), desc=build_meta_description(player),
        canon=player_url(key), og_type="profile", image=img, image_alt=alt,
        h1=f"Where has {name} played?", lede=build_description(player),
        body_extra=story,
        robots="" if indexed else ROBOTS_NOINDEX,
        pre_cta=(dl + "\n" if dl else ""),
        extra=table,
        app_href=f"../index.html?player={quote(key)}",
        cta=f"Open {name}'s interactive career map",
        head_extra=person_jsonld(player) + "\n")


# --- team pages -------------------------------------------------------------
def build_team_title(franchise: str) -> str:
    return (f"Every Player Who Has Played for the {franchise} | HoopsMatic")


def build_team_description(franchise: str, team: dict) -> str:
    alumni = team.get("alumni_count") or len(team.get("roster", []))
    eras = [e.get("name") for e in (team.get("relocations") or []) if e.get("name")]
    era_txt = ""
    if len(eras) > 1:
        era_txt = f", back through the {eras[0]} years"
    out = (f"All {alumni} players who have suited up for the {franchise}"
           f"{era_txt}: every name, every season, and where each went next.")
    return out if len(out) <= DESC_MAX else out[:DESC_MAX - 1].rstrip(" ,") + "."


def render_team(franchise: str, team: dict) -> str:
    roster = team.get("roster") or []
    rows = "\n".join(
        "<tr>"
        f"<td class=\"wrap\"><a class=\"link\" href=\"../player/{slug(r['player'])}.html\">{esc(r['player'])}</a></td>"
        f"<td class=\"yr\">{esc(r.get('years'))}</td>"
        f"<td>{esc(r.get('stint_team'))}</td>"
        f"<td>{esc(r.get('current_team'))}</td>"
        "</tr>" for r in roster if r.get("player"))
    table = ('<div class="table-wrap"><table class="ct">'
             '<thead><tr><th>Player</th><th>Years</th>'
             '<th>Era name</th><th>Now with</th></tr></thead>\n'
             f"<tbody>\n{rows}\n</tbody></table></div>") if rows else \
        '<p class="empty">No roster on record yet.</p>'

    eras = team.get("relocations") or []
    if len(eras) > 1:
        spans = " → ".join(
            f"{esc(e.get('name'))} ({e.get('start_year') or 'founding'}"
            f"–{e.get('end_year') or 'present'})" for e in eras)
        table = f'<p class="facts">{spans}</p>\n' + table

    return _shell(
        title=build_team_title(franchise),
        desc=build_team_description(franchise, team),
        canon=team_url(franchise), og_type="website",
        h1=f"Every player who has played for the {franchise}",
        lede=build_team_description(franchise, team), extra=table,
        app_href=f"../teams.html?team={quote(franchise)}",
        cta=f"Open the {franchise} team page")


def write_all_teams(teams: dict, out_dir: Path = TEAM_DIR) -> dict:
    return _write_set({f: render_team(f, t) for f, t in teams.items()}, out_dir)


# --- country pages ----------------------------------------------------------
def build_country_title(country: str) -> str:
    # Says clubs, because clubs are what the page lists. Promising "every
    # player" and then showing a club table is the kind of mismatch that gets
    # a click and loses it again.
    return f"NBA Players in {country}: Every Club They Have Played For | HoopsMatic"


def build_country_description(country: str, players: int, clubs: int) -> str:
    out = (f"{players} NBA players have played in {country}, across {clubs} "
           f"clubs. Every club, and how many NBA players each has had.")
    return out if len(out) <= DESC_MAX else out[:DESC_MAX - 1].rstrip(" ,") + "."


def render_country(country: str, clubs: list, player_count: int) -> str:
    shown = clubs[:COUNTRY_CLUB_CAP]
    rows = "\n".join(
        "<tr>"
        f"<td>{esc(c['club'])}</td><td>{esc(c.get('city'))}</td>"
        f"<td class=\"yr\">{c['players']}</td>"
        "</tr>" for c in shown)
    table = ('<div class="table-wrap"><table class="ct">'
             '<thead><tr><th>Club</th><th>City</th>'
             '<th>NBA players</th></tr></thead>\n'
             f"<tbody>\n{rows}\n</tbody></table></div>") if rows else \
        '<p class="empty">No clubs on record yet.</p>'
    if len(clubs) > len(shown):
        table += (f'\n<p class="foot">Showing the {len(shown)} clubs with the '
                  f'most NBA alumni, of {len(clubs)}. The interactive map has '
                  f'them all.</p>')

    return _shell(
        title=build_country_title(country),
        desc=build_country_description(country, player_count, len(clubs)),
        canon=country_url(country), og_type="website",
        h1=f"NBA players in {country}",
        lede=build_country_description(country, player_count, len(clubs)),
        extra=table,
        app_href=f"../teams.html?country={quote(country)}",
        cta=f"Open the {country} page on the map")


def country_rollup(players: list) -> dict:
    """{country: (player_count, [{club, city, players} ... desc])}."""
    from collections import defaultdict
    per_country_players = defaultdict(set)
    per_club = defaultdict(set)
    club_city = {}
    for p in players:
        key = p.get("player")
        for st in p.get("career_history", []) or []:
            c = (st.get("country") or "").strip()
            team = (st.get("team") or "").strip()
            if not c or not team:
                continue
            per_country_players[c].add(key)
            per_club[(c, team)].add(key)
            if st.get("city"):
                club_city.setdefault((c, team), st["city"])
    out = {}
    for c, names in per_country_players.items():
        clubs = [{"club": t, "city": club_city.get((c, t), ""),
                  "players": len(v)}
                 for (cc, t), v in per_club.items() if cc == c]
        clubs.sort(key=lambda r: (-r["players"], r["club"]))
        out[c] = (len(names), clubs)
    return out


def write_all_countries(players: list, out_dir: Path = COUNTRY_DIR) -> dict:
    roll = country_rollup(players)
    return _write_set({c: render_country(c, clubs, n)
                       for c, (n, clubs) in roll.items()}, out_dir)


# Published URLs whose subject no longer exists, and the page that replaced
# each. GitHub Pages has no server redirects, so the URL keeps a real file: a
# meta refresh for the visitor and a canonical for the crawler, both pointing
# at the survivor. Listed by hand rather than inferred -- a page that vanishes
# because its data legitimately went away should NOT get a stub -- and never
# added to sitemap.xml, which advertises destinations, not redirects.
#
#   country/england.html: every UK club now carries "United Kingdom", the
#   label geo.COUNTRY_ALIASES has always folded England into, so the country
#   "England" no longer exists in the data and its page stopped generating.
#
#   player/herb-jones.html: "Herb Jones" was the same Pelicans forward as
#   "Herbert Jones", under the roster's spelling (scripts/merge_herb_jones.py).
#   The record was folded into "Herbert Jones", which keeps "Herb Jones" as an
#   alias.
#
#   player/jermaine-samuels-jr.html and player/walt-lemon-jr.html: each player
#   had two records, one under the old name of his Wikipedia article and one
#   under the new. They were folded into the older one (December 2026).
REDIRECTS: dict[str, dict[str, str]] = {
    "country": {"england": "united-kingdom"},
    "player": {"herb-jones": "herbert-jones",
               "jermaine-samuels-jr": "jermaine-samuels",
               "walt-lemon-jr": "walter-lemon-jr"},
}


def redirect_stub(target_url: str, target_slug: str, depth: str = "..") -> str:
    """A page that exists only to send a visitor (and a crawler) onward."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<!-- Generated by scripts/prerender.py. This URL was published before its
     subject was merged away; it redirects rather than 404s. -->
<meta http-equiv="refresh" content="0; url={esc(target_slug)}">
<link rel="canonical" href="{esc(target_url)}">
<meta name="robots" content="noindex, follow">
<title>Redirecting…</title>
</head>
<body>
<p>This page has moved. <a href="{esc(target_slug)}">Continue</a>.</p>
</body>
</html>
"""


def _redirect_pages(out_dir: Path) -> dict:
    """{filename: html} for the stubs belonging to `out_dir`."""
    kind = out_dir.name
    out = {}
    for old, new in (REDIRECTS.get(kind) or {}).items():
        target_url = f"{SITE_BASE_URL}/{kind}/{new}.html"
        out[f"{old}.html"] = redirect_stub(target_url, f"{new}.html")
    return out


def _write_set(pages: dict, out_dir: Path) -> dict:
    """Write {key: html} as <slug>.html, only when the bytes change.

    Redirect stubs for retired URLs in this directory are written alongside,
    and counted as expected so the stale sweep below cannot delete them on the
    next run.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    expected, written, unchanged = set(), 0, 0
    for fname, html in _redirect_pages(out_dir).items():
        path = out_dir / fname
        expected.add(fname)
        body = html.encode("utf-8")
        if path.exists() and path.read_bytes() == body:
            unchanged += 1
        else:
            path.write_bytes(body)
            written += 1
    for key, html in pages.items():
        if not str(key or "").strip():
            continue
        path = out_dir / f"{slug(key)}.html"
        expected.add(path.name)
        body = html.encode("utf-8")
        if path.exists() and path.read_bytes() == body:
            unchanged += 1
            continue
        path.write_bytes(body)
        written += 1
    removed = 0
    for stale in out_dir.glob("*.html"):
        if stale.name not in expected:
            stale.unlink()
            removed += 1
    return {"written": written, "unchanged": unchanged,
            "removed": removed, "total": len(expected)}


def write_all(players: list, out_dir: Path = PLAYER_DIR) -> dict:
    """Write one page per player. Returns {written, unchanged, removed, total}.

    Only rewrites a file whose bytes changed, so an auto-update commit carries
    the players that actually moved rather than the whole set. Pages for names
    no longer in the database are deleted, so a rename cannot strand a URL that
    outlives its data.
    """
    shared = _SharedIndex(players)
    pages = {}
    for p in players:
        key = str(p.get("player") or "").strip()
        if not key:
            continue
        indexed = index_keep.is_indexed(p, player_url(key))
        pages[key] = render(p, indexed=indexed,
                            similar=shared.with_notes(key) if indexed else None)
    return _write_set(pages, out_dir)


if __name__ == "__main__":
    # NOT the regeneration entry point. scripts/build_dashboard_data.py is:
    # it writes the seven derived data files AND calls into here and og_cards,
    # so running it is what keeps the whole set consistent.
    #
    # The trap this warning exists for: team pages are rendered from
    # data/team_pages.json, which build_dashboard_data.py writes. Run standalone
    # after the career data changed, this reads the OLD team_pages.json, renders
    # pages that match it, and reports "30 unchanged" -- a green count measured
    # against a stale input. That is how a club-merge round shipped with the
    # dashboard and every team page still carrying pre-merge club names.
    print("note: this is a partial regeneration. Run "
          "scripts/build_dashboard_data.py to rebuild everything, or "
          "--check it afterwards.\n")
    CAREERS = ROOT / "data" / "players" / "nba_players_careers.json"
    TEAM_PAGES = ROOT / "data" / "team_pages.json"
    players = json.loads(CAREERS.read_text(encoding="utf-8"))
    for label, stats in (
            ("player", write_all(players)),
            ("team", write_all_teams(json.loads(
                TEAM_PAGES.read_text(encoding="utf-8"))["teams"])),
            ("country", write_all_countries(players))):
        print(f"{label} pages: {stats['total']} total, {stats['written']} written, "
              f"{stats['unchanged']} unchanged, {stats['removed']} removed")

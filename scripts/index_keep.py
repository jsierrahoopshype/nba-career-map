"""Which player pages stay in Google, and why.

The scaled-content audit (hoopsmatic-seo-audit/SCALED_CONTENT.md, 2026-12-01)
found 5,329 Career Map URLs in the sitemap with ~68 words of their own each and
80% of them with no visit in 28 days. This module is the keep rule that answers
it. A player page stays indexable if ANY of:

  (a) traffic     1+ visit in the audit repo's data/traffic/daily.json over the
                  same window the audit used (the latest 28 complete days).
                  Decided ONCE and frozen in data/index_keep.json: the daily
                  pipeline never re-reads traffic, so a page cannot flap in
                  and out of the index with a week of bot visits.
  (b) all_star    all_star_count >= 1. (The career database holds no All-NBA
                  or award data, so the All-Star count is the whole of (b).)
  (c) nba_active  status == nba_active.

(b) and (c) are re-evaluated on every build, so a future All-Star or a player
who reaches the NBA is kept automatically, whether or not he is in the file.
A page kept in the file stays kept when his status later changes.

Everything else is PRUNED: the page keeps working and keeps its links, but its
<head> carries one robots meta "noindex, follow" and sitemap.xml drops it.

Team, club, country, city and view pages are not touched by any of this.

CLI (one-off; the pipeline never runs it):
    python3 scripts/index_keep.py --traffic ../hoopsmatic-seo-audit/data/traffic/daily.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from player_status import NBA_ACTIVE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
KEEP_FILE = ROOT / "data" / "index_keep.json"
CAREERS = ROOT / "data" / "players" / "nba_players_careers.json"

WINDOW_DAYS = 28  # same window as scaled_content_audit.py's load_visits()

# A player page under the current path or the older /career-maps/ one (both
# served the same file), with or without ".html" and a trailing slash.
_PLAYER_PATH = re.compile(
    r"^/(?:nba-career-map|career-maps)/player/([^/?#]+?)(?:\.html)?/?$")

_KEPT_URLS: frozenset | None = None


def _kept_urls() -> frozenset:
    """URLs the frozen file marks kept. Read once, lazily."""
    global _KEPT_URLS
    if _KEPT_URLS is None:
        try:
            doc = json.loads(KEEP_FILE.read_text(encoding="utf-8"))
            _KEPT_URLS = frozenset(r["url"] for r in doc.get("pages", [])
                                   if r.get("kept"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            _KEPT_URLS = None
            return frozenset()
    return _KEPT_URLS


def keep_file_loaded() -> bool:
    _kept_urls()
    return _KEPT_URLS is not None


def reset_cache() -> None:
    """For tests that point KEEP_FILE somewhere else."""
    global _KEPT_URLS
    _KEPT_URLS = None


def live_reasons(player: dict) -> list[str]:
    """Rules (b) and (c): read from the record on every build."""
    out = []
    try:
        if int(player.get("all_star_count") or 0) >= 1:
            out.append("all_star")
    except (TypeError, ValueError):
        pass
    if (player.get("status") or "") == NBA_ACTIVE:
        out.append("nba_active")
    return out


def is_indexed(player: dict, url: str) -> bool:
    """True when the player's page belongs in Google and in sitemap.xml.

    With no keep file at all (a fresh checkout that lost it) every page stays
    indexed: the pre-rule behaviour, never a mass noindex by accident.
    """
    if not keep_file_loaded():
        return True
    return url in _kept_urls() or bool(live_reasons(player))


# --- the one-off decision ----------------------------------------------------
def load_visits(daily_path: Path) -> tuple[Counter, str, str]:
    """{player slug: visits} over the audit's window, plus the window bounds.

    Mirrors scaled_content_audit.load_visits(): the days before the file's
    "updated" date, the last 28 of them, visits = the second number of each
    path's [pageViews, visits] pair.
    """
    data = json.loads(Path(daily_path).read_text(encoding="utf-8"))
    days = data.get("days", {})
    updated = (data.get("updated") or "")[:10]
    window = sorted(d for d in days if not updated or d < updated)[-WINDOW_DAYS:]
    visits: Counter = Counter()
    for d in window:
        for path, vals in (days[d].get("paths") or {}).items():
            m = _PLAYER_PATH.match(path.split("?", 1)[0].split("#", 1)[0])
            if not m:
                continue
            v = vals[1] if isinstance(vals, list) and len(vals) > 1 else 0
            visits[m.group(1).lower()] += v or 0
    return visits, (window[0] if window else ""), (window[-1] if window else "")


def decide(players: list, visits: Counter, slug, url_of) -> list[dict]:
    rows = []
    for p in sorted(players, key=lambda p: slug(p["player"])):
        name = str(p.get("player") or "").strip()
        if not name:
            continue
        reasons = (["visits"] if visits.get(slug(name), 0) > 0 else []) + live_reasons(p)
        rows.append({"url": url_of(name), "kept": bool(reasons),
                     "reason": "+".join(reasons) if reasons else
                     "no visits in the window, no All-Star selection, not NBA-active"})
    return rows


def main() -> None:
    import prerender  # here, not at the top: prerender imports this module
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--traffic", required=True,
                    help="path to hoopsmatic-seo-audit/data/traffic/daily.json")
    args = ap.parse_args()

    players = json.loads(CAREERS.read_text(encoding="utf-8"))
    visits, w0, w1 = load_visits(Path(args.traffic))
    rows = decide(players, visits, prerender.slug, prerender.player_url)
    kept = [r for r in rows if r["kept"]]
    by_rule = Counter(part for r in kept for part in r["reason"].split("+"))
    doc = {
        "rule": ("A player page stays in Google if ANY of: (a) 1+ visit in "
                 "hoopsmatic-seo-audit data/traffic/daily.json over the window "
                 "below (frozen here); (b) all_star_count >= 1; (c) status "
                 "nba_active. (b) and (c) are also re-checked on every build."),
        "traffic_window": [w0, w1],
        "counts": {"pages": len(rows), "kept": len(kept),
                   "pruned": len(rows) - len(kept),
                   "kept_by_visits": by_rule.get("visits", 0),
                   "kept_by_all_star": by_rule.get("all_star", 0),
                   "kept_by_nba_active": by_rule.get("nba_active", 0)},
        "pages": rows,
    }
    # One page per line keeps a later diff readable.
    head = {k: v for k, v in doc.items() if k != "pages"}
    body = json.dumps(head, ensure_ascii=False, indent=1)[:-2]
    lines = ",\n".join(" " + json.dumps(r, ensure_ascii=False) for r in rows)
    KEEP_FILE.write_text(body + ',\n "pages": [\n' + lines + "\n ]\n}\n",
                         encoding="utf-8")
    json.loads(KEEP_FILE.read_text(encoding="utf-8"))  # must round-trip
    print(json.dumps(doc["counts"], indent=1))


if __name__ == "__main__":
    main()

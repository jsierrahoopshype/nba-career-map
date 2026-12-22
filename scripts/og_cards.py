"""Generate a per-player Open Graph card: their real route, drawn.

Now that every player has a prerendered page, the shared career-map image is
the one thing left that is identical across all of them. This draws each
player's own card in the same visual language: red arcs crossing a pale
basemap, their actual stints as the route, their name, and the headline counts.

SCOPE. Not every player gets one. Measured at 1200x630, a card is about 22 KB
after flattening for compression, so all 5,179 would be 111 MB against a 34 MB
repo -- and every daily CI run clones that. Cards are therefore generated for
the players whose pages plausibly get shared: anyone currently active (NBA or
overseas) plus every All-Star, about 1,300 of them, roughly 28 MB. Everyone
else keeps the shared career-map image, which is what they have today, so
nobody loses anything.

Daily cost is small either way: a card is rewritten only when its bytes change,
and the fields it draws from move for 3 to 8 players a day.

HEADSHOTS come from the nba-headshots repo, which holds the ~570 current
players. That covers around 545 of ours. The cards draw its face-fill files
(the one HoopsMatic headshot: the face fills the circle, on light grey); a
player without one gets his initials in the same circle.

Run:  python3 scripts/og_cards.py            # generate
      python3 scripts/og_cards.py --refresh-world   # re-download the outlines
"""
from __future__ import annotations

import argparse
import io
import hashlib
import json
import math
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prerender import _clubs, slug  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parent.parent
CAREERS = ROOT / "data" / "players" / "nba_players_careers.json"
INDEX_HTML = ROOT / "index.html"
WORLD = ROOT / "assets" / "world.geo.json"
CARD_DIR = ROOT / "assets" / "og" / "player"
# Sidecar of input signatures. Without it every pipeline run would re-render all
# 1,300 cards AND re-fetch every portrait just to discover the bytes are
# identical -- about 50 minutes a day to change nothing. With it a run touches
# only the players whose card inputs actually moved.
SIGNATURES = CARD_DIR / "signatures.json"

W, H = 1200, 630
PANEL_H = 150

# The basemap is rendered at 3x and each card crops the part its route needs.
# A career spent entirely in the USA should not hand 80% of the frame to Asia,
# and cropping a hi-res map keeps the coastline crisp at any zoom.
SCALE = 3
BW, BH = W * SCALE, H * SCALE
# Never zoom past this span, or a one-city career fills the frame with a single
# country and the map stops being recognisable.
MIN_SPAN_X = BW * 0.18
VIEW_PAD = 0.18

# Public-domain simplified world outlines (Natural Earth derived), committed to
# assets/ so a run never fetches geometry. --refresh-world re-downloads it.
WORLD_GEOJSON = ("https://raw.githubusercontent.com/johan/world.geo.json/"
                 "master/countries.geo.json")
HEADSHOT_INDEX = ("https://raw.githubusercontent.com/jsierrahoopshype/"
                  "nba-headshots/main/players/metadata/players.json")
# The same repo also ships players_all.json: the current roster PLUS retired and
# historical players, 1,788 face crops against players.json's 572. The site's
# cards keep the current-roster index they have always used; callers that want
# the wider net ask for it (see Headshots(index_url=...)).
HEADSHOT_INDEX_ALL = ("https://raw.githubusercontent.com/jsierrahoopshype/"
                      "nba-headshots/main/players/metadata/players_all.json")
HEADSHOT_FACE = ("https://raw.githubusercontent.com/jsierrahoopshype/"
                 "nba-headshots/main/players/headshots/face/")
# The site's cards use face-fill (320px WebP, same file stems as face/). Its
# .hashes.json lists the players that have one. quiz_clips.py and
# commons_photos.py keep the face/ cut-outs their masking is built around.
HEADSHOT_FACE_FILL = ("https://raw.githubusercontent.com/jsierrahoopshype/"
                      "nba-headshots/main/players/headshots/face-fill-320/")
FACE_FILL_LIST = ("https://raw.githubusercontent.com/jsierrahoopshype/"
                  "nba-headshots/main/players/headshots/face-fill/.hashes.json")
CIRCLE = (232, 232, 237)      # #e8e8ed, behind every portrait
INITIALS = (142, 142, 147)    # #8e8e93

WATER = (214, 232, 247)
LAND = (247, 246, 243)
COAST = (223, 224, 226)
RED = (214, 40, 40)
INK = (29, 29, 31)
MUTED = (110, 110, 115)

FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")


def _font(name: str, size: int):
    return ImageFont.truetype(str(FONT_DIR / name), size)


def project(lon: float, lat: float, w: int = W, h: int = H) -> tuple[float, float]:
    """Equirectangular, cropped to the inhabited band so the map fills the frame."""
    return (lon + 180.0) / 360.0 * w, (85.0 - lat) / 150.0 * h


def route_view(pts: list) -> tuple[float, float, float, float]:
    """The crop box, in basemap pixels, that frames this route.

    Pads the bounding box, enforces a floor on the zoom and the card's aspect
    ratio, then slides the box back inside the map if padding pushed it out.
    """
    if not pts:
        return (0, 0, BW, BH)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)

    # The route is framed in the MAP area, which is the card minus the text
    # panel; the crop is then extended downward so the panel covers map the
    # route does not use. Without this a southern stop lands under the text.
    map_h = H - PANEL_H
    raw_x, raw_y = x1 - x0, y1 - y0

    # Fit the route in the map area ABOVE the panel, with as much breathing
    # room as will fit. A tall route (Vilnius down to Adelaide) only needs less
    # padding, not a different frame -- trading padding away first is what keeps
    # the southernmost stop out from behind the text.
    span_x = route_y = total_y = None
    pad = VIEW_PAD
    while pad >= 0.03:
        need_x, need_y = raw_x * (1 + pad * 2), raw_y * (1 + pad * 2)
        cand = min(max(need_x, need_y * (W / map_h), MIN_SPAN_X), BW)
        if cand * (H / W) <= BH and cand * (map_h / W) >= need_y:
            span_x = cand
            total_y, route_y = cand * (H / W), cand * (map_h / W)
            break
        pad -= 0.03
    if span_x is None:
        # Genuinely too tall for the map area: fit the whole card instead. Some
        # arcs pass behind the panel, but every stop stays on the card.
        need_x, need_y = raw_x * 1.06, raw_y * 1.06
        span_x = min(max(need_x, need_y * (W / H), MIN_SPAN_X), BW)
        total_y = min(span_x * (H / W), BH)
        span_x = total_y * (W / H)
        route_y = total_y

    # Deliberately NOT clamped inside the basemap. Clamping was what pushed a
    # route with a far-southern stop down behind the panel: there simply is not
    # always enough map below the route to hold the panel's strip. Crops that
    # run past the edge are filled with water by crop_view(), which costs
    # nothing and keeps the route where it belongs.
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    left = cx - span_x / 2
    top = cy - route_y / 2
    return (left, top, left + span_x, top + total_y)


# --- coordinates: the same lookup, and the same fallback jitter, as the app ---
def _js_object(name: str) -> dict:
    text = INDEX_HTML.read_text(encoding="utf-8")
    m = re.search(rf"const {name}\s*=\s*", text)
    if not m:
        return {}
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
    return json.loads(text[i:j + 1])


class Coords:
    def __init__(self):
        self.coords = _js_object("COORDS")
        self.fallback = _js_object("FALLBACK")

    def get(self, city: str, state: str, country: str):
        if not city:
            return None
        for k in (f"{city}|{state or ''}|{country or ''}", f"{city}||{country or ''}"):
            if k in self.coords:
                return self.coords[k]
        base = self.fallback.get(country)
        if not base:
            return None
        # Mirrors getCoords()'s deterministic per-city offset so a card and the
        # live map put the same club in the same place.
        h = 0
        for ch in city:
            h = ((h << 5) - h + ord(ch)) & 0xFFFFFFFF
        if h >= 2 ** 31:
            h -= 2 ** 32
        return [base[0] + ((h % 100) - 50) / 30, base[1] + (((h >> 8) % 100) - 50) / 30]


def load_rings() -> list:
    """Country outlines as (minx, miny, maxx, maxy, points) in map pixels.

    Flattened once per run and reused by every card.
    """
    geo = json.loads(WORLD.read_text(encoding="utf-8"))
    out = []
    for f in geo["features"]:
        g = f["geometry"]
        rings = (g["coordinates"] if g["type"] == "Polygon"
                 else [c for part in g["coordinates"] for c in part])
        for ring in rings:
            pts = [project(p[0], p[1], BW, BH) for p in ring]
            if len(pts) < 3:
                continue
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            out.append((min(xs), min(ys), max(xs), max(ys), pts))
    return out


def draw_map(rings: list, left: float, top: float, right: float, bottom: float):
    """Draw the basemap AT the crop, straight from the vectors.

    The obvious alternative -- rasterise the world once and scale the crop --
    was measured and rejected: upscaling turns crisp coastlines into gradients,
    which defeats the colour quantisation and more than doubles the bytes (50 KB
    a card against 20 KB). Drawing at the target size keeps the map flat, a
    handful of colours, and sharp at any zoom.

    Anything outside the map band is water, which is what is actually there:
    the projection is cropped to the inhabited latitudes, so beyond its edges
    is ocean and polar sea.
    """
    im = Image.new("RGB", (W, H), WATER)
    d = ImageDraw.Draw(im)
    sx, sy = W / (right - left), H / (bottom - top)
    for x0, y0, x1, y1, pts in rings:
        if x1 < left or x0 > right or y1 < top or y0 > bottom:
            continue
        d.polygon([((x - left) * sx, (y - top) * sy) for x, y in pts],
                  fill=LAND, outline=COAST)
    return im


def refresh_world() -> None:
    with urllib.request.urlopen(WORLD_GEOJSON, timeout=120) as r:
        WORLD.write_bytes(r.read())
    print(f"wrote {WORLD.relative_to(ROOT)} ({WORLD.stat().st_size:,} bytes)")


# --- headshots ---------------------------------------------------------------
def _norm(name: str) -> str:
    import unicodedata
    n = "".join(c for c in unicodedata.normalize("NFKD", name or "")
                if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", n.lower())


class Headshots:
    """Lazy, failure-tolerant access to the nba-headshots repo."""

    def __init__(self, enabled: bool = True, index_url: str = HEADSHOT_INDEX,
                 face_fill: bool = False):
        self.by_name: dict[str, str] = {}
        self.cache: dict[str, object] = {}
        self.enabled = enabled
        self.index_url = index_url
        # face_fill: by_name maps to "<stem>.webp" in face-fill-320/, and only
        # for players face-fill has (the rest get initials).
        self.face_fill = face_fill
        if not enabled:
            return
        try:
            with urllib.request.urlopen(self.index_url, timeout=60) as r:
                doc = json.loads(r.read().decode("utf-8"))
            for rec in doc.get("players", []):
                shot = rec.get("headshot") or {}
                if shot.get("face") and shot.get("filename"):
                    self.by_name[_norm(rec.get("full_name", ""))] = shot["filename"]
        except Exception as exc:  # noqa: BLE001
            # Never fail a build over portraits: every card has a fallback.
            print(f"  [headshots] index unavailable ({exc}); no portraits")
            self.enabled = False
            return
        if face_fill:
            try:
                with urllib.request.urlopen(FACE_FILL_LIST, timeout=60) as r:
                    stems = set(json.loads(r.read().decode("utf-8"))["files"])
            except Exception as exc:  # noqa: BLE001
                print(f"  [headshots] face-fill list unavailable ({exc}); no portraits")
                self.enabled = False
                return
            self.by_name = {k: v.rsplit(".", 1)[0] + ".webp"
                            for k, v in self.by_name.items()
                            if v.rsplit(".", 1)[0] in stems}

    def face(self, name: str):
        if not self.enabled:
            return None
        fn = self.by_name.get(_norm(name))
        if not fn:
            return None
        if fn in self.cache:
            return self.cache[fn]
        try:
            base = HEADSHOT_FACE_FILL if self.face_fill else HEADSHOT_FACE
            with urllib.request.urlopen(base + fn, timeout=60) as r:
                im = Image.open(io.BytesIO(r.read())).convert("RGBA")
        except Exception:  # noqa: BLE001
            im = None
        self.cache[fn] = im
        return im


# How quiz_clips.py fits a face/ cut-out into its frame (the cards draw
# face-fill files as they are).
PORTRAIT_PAD = 0.08    # breathing room around the subject, as a share of it
HEAD_BIAS = 0.08       # where in the vertical overflow the square crop starts


def content_box(im):
    """The part of the image that actually has something in it.

    An official NBA "face" crop is a 256x256 PNG whose cut-out subject occupies
    about 111x152 of it -- 43% of the width -- and the rest is transparent
    padding. Scaling the whole image into the frame therefore puts a small head
    in a big circle. The bounding box of the opaque pixels is what should be
    fitted instead.
    """
    box = im.getchannel("A").getbbox() if im.mode == "RGBA" else None
    if box is None:
        box = im.getbbox()
    return box or (0, 0, im.width, im.height)


def cover_square(im, size: int, *, pad: float = PORTRAIT_PAD,
                 bias: float = HEAD_BIAS):
    """Crop to the subject and cover-crop that to a square of `size`.

    Cover, not fit: the square is filled and the overflow is cropped away. The
    vertical crop is taken from near the top, so a tall subject loses its feet
    rather than the top of its head.
    """
    x0, y0, x1, y1 = content_box(im)
    p = int(min(x1 - x0, y1 - y0) * pad)
    im = im.crop((max(0, x0 - p), max(0, y0 - p),
                  min(im.width, x1 + p), min(im.height, y1 + p)))
    fw, fh = im.size
    k = size / max(1, min(fw, fh))
    im = im.resize((max(size, round(fw * k)), max(size, round(fh * k))),
                   Image.LANCZOS)
    fw, fh = im.size
    left = int(round((fw - size) / 2))
    top = int(round((fh - size) * bias))
    return im.crop((left, top, left + size, top + size))


def initials(name: str) -> str:
    """First letters of the first and last name (suffixes like Jr. skipped)."""
    w = [x for x in re.sub(r"[.,]", "", name or "").split()
         if x.lower() not in ("jr", "sr", "ii", "iii", "iv")]
    return (w[0][0] + (w[-1][0] if len(w) > 1 else "")).upper() if w else ""


def _draw_initials(im, box, name: str):
    """No portrait: the player's initials in the same grey circle."""
    x, y, size = box
    d = ImageDraw.Draw(im)
    d.ellipse([x, y, x + size - 1, y + size - 1], fill=CIRCLE)
    ini = initials(name)
    if ini:
        d.text((x + size / 2, y + size / 2), ini,
               font=_font("DejaVuSans-Bold.ttf", int(size * 0.36)),
               fill=INITIALS, anchor="mm")


def _arc(p0, p1, lift=0.26, n=30):
    (x0, y0), (x1, y1) = p0, p1
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = x1 - x0, y1 - y0
    cx, cy = mx - dy * lift, my + dx * lift
    return [((1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x1,
             (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y1)
            for t in (i / n for i in range(n + 1))]


def _years(hist) -> str:
    ys = [int(y) for s in hist for y in re.findall(r"\d{4}", s.get("years") or "")]
    if not ys:
        return "—"
    lo, hi = min(ys), max(ys)
    return f"{lo}–{hi}" if lo != hi else str(lo)


def render_card(player: dict, rings: list, coords: Coords, shots: Headshots):
    hist = player.get("career_history", []) or []

    hi = []
    for st in hist:
        c = coords.get((st.get("city") or "").strip(),
                       (st.get("state") or "").strip(),
                       (st.get("country") or "").strip())
        if c:
            hi.append(project(c[1], c[0], BW, BH))

    left, top, right, bottom = route_view(hi)
    im = draw_map(rings, left, top, right, bottom)
    sx, sy = W / (right - left), H / (bottom - top)
    pts = [((x - left) * sx, (y - top) * sy) for x, y in hi]
    d = ImageDraw.Draw(im, "RGBA")

    # Earlier stops fade, the latest reads strongest, so the route has direction.
    for i in range(len(pts) - 1):
        frac = (i + 1) / max(1, len(pts) - 1)
        d.line(_arc(pts[i], pts[i + 1]), fill=RED + (int(70 + 150 * frac),),
               width=4, joint="curve")
    for i, (x, y) in enumerate(pts):
        r = 8 if i == len(pts) - 1 else 6
        d.ellipse([x - r, y - r, x + r, y + r], fill=RED,
                  outline=(255, 255, 255), width=2)

    d.rectangle([0, H - PANEL_H, W, H], fill=(255, 255, 255, 236))
    d.line([(0, H - PANEL_H), (W, H - PANEL_H)], fill=(0, 0, 0, 22), width=2)

    portrait = 112
    px, py = W - portrait - 48, H - PANEL_H + (PANEL_H - portrait) // 2
    face = shots.face(player.get("display_name") or player.get("player") or "")
    if face is not None:
        # face-fill is already framed (the face fills the square), so it is
        # scaled to the circle as is, on the same grey the initials use.
        cut = face.resize((portrait, portrait), Image.LANCZOS)
        tile = Image.new("RGB", (portrait, portrait), CIRCLE)
        tile.paste(cut, (0, 0), cut if cut.mode == "RGBA" else None)
        mask = Image.new("L", (portrait, portrait), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, portrait, portrait], fill=255)
        im.paste(tile, (px, py), mask)
    else:
        _draw_initials(im, (px, py, portrait),
                       player.get("display_name") or player.get("player") or "")

    name = player.get("display_name") or player.get("player") or ""
    size = 54 if len(name) <= 22 else (44 if len(name) <= 30 else 36)
    d.text((48, H - PANEL_H + 20), name, font=_font("DejaVuSans-Bold.ttf", size),
           fill=INK)

    clubs = len(_clubs(hist))   # one franchise is one team, whatever its names
    countries = len({(s.get("country") or "").strip() for s in hist} - {""})
    stats = [(str(clubs), "TEAMS"), (str(countries), "COUNTRIES"),
             (_years(hist), "YEARS"), (str(len(hist)), "STOPS")]
    fs, fl = _font("DejaVuSans-Bold.ttf", 32), _font("DejaVuSans.ttf", 17)
    x = 48
    for val, lab in stats:
        d.text((x, H - 76), val, font=fs, fill=RED)
        d.text((x, H - 38), lab, font=fl, fill=MUTED)
        x += max(d.textlength(val, font=fs), d.textlength(lab, font=fl)) + 46
    return im


# Bumped whenever render_card's output changes for unchanged inputs.
# 2: portraits cover-crop to the subject instead of scaling the whole image.
# 3: face-fill portraits on a grey circle; initials instead of a silhouette.
CARD_VERSION = 3


def card_signature(player: dict, face_file: str | None) -> str:
    """Everything a card is drawn from, hashed.

    Anything that changes the image must appear here: the name, the route, the
    counts, and which portrait file is used -- plus CARD_VERSION, because a
    change to how the card is DRAWN moves no input and would otherwise leave
    every card untouched behind the incremental short-circuit.
    """
    hist = player.get("career_history", []) or []
    payload = [
        CARD_VERSION,
        player.get("display_name") or player.get("player"),
        player.get("status"),
        face_file or "",
        [[s.get("years"), s.get("team"), s.get("city"), s.get("state"),
          s.get("country")] for s in hist],
    ]
    # Only where a franchise appears under two names, so no other card redraws.
    teams = len(_clubs(hist))
    if teams != len({(s.get("team") or "").strip() for s in hist} - {""}):
        payload.append({"teams": teams})
    return hashlib.sha1(json.dumps(payload, ensure_ascii=False,
                                   sort_keys=True).encode()).hexdigest()


def selected(players: list) -> list:
    """Currently active anywhere, plus every All-Star. See SCOPE above."""
    return [p for p in players
            if p.get("status") in ("nba_active", "overseas_active")
            or p.get("all_star")]


def write_all(players: list, out_dir: Path = CARD_DIR,
              headshots: bool = True) -> dict:
    """Draw a card per selected player, skipping any whose inputs are unchanged.

    The skip is what makes a daily run viable. Without it every run re-renders
    all 1,300 cards AND re-fetches every portrait purely to discover the bytes
    are identical, which measured at roughly four minutes of CPU plus the whole
    portrait download, every day, to change nothing.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    sig_path = out_dir / SIGNATURES.name
    try:
        old_sigs = json.loads(sig_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        old_sigs = {}
    new_sigs: dict[str, str] = {}

    coords, shots = Coords(), Headshots(enabled=headshots, face_fill=True)
    rings = None          # geometry is only loaded if something needs drawing
    expected, written, unchanged, faces = set(), 0, 0, 0

    for p in selected(players):
        key = str(p.get("player") or "").strip()
        if not key:
            continue
        name = p.get("display_name") or key
        path = out_dir / f"{slug(key)}.png"
        expected.add(path.name)

        # Looked up, not downloaded: this is the filename, and knowing it is
        # enough to decide whether the card needs redrawing at all.
        face_file = shots.by_name.get(_norm(name)) if shots.enabled else None
        if face_file:
            faces += 1
        sig = card_signature(p, face_file)
        new_sigs[path.name] = sig
        if old_sigs.get(path.name) == sig and path.exists():
            unchanged += 1
            continue

        if rings is None:
            rings = load_rings()
        im = render_card(p, rings, coords, shots)
        # Flattened to a fixed palette: with a vector map the card is a handful
        # of flat colours plus a portrait. A face-fill portrait is big enough
        # that 32 colours posterise it (skin borrows the route's red), so cards
        # with one get 64; about 2.5 KB more each.
        buf = io.BytesIO()
        im.quantize(colors=64 if face_file else 32,
                    dither=Image.NONE).save(buf, "PNG", optimize=True)
        body = buf.getvalue()
        if path.exists() and path.read_bytes() == body:
            unchanged += 1
            continue
        path.write_bytes(body)
        written += 1

    removed = 0
    for stale in out_dir.glob("*.png"):
        if stale.name not in expected:
            stale.unlink()
            removed += 1
    sig_path.write_text(json.dumps(new_sigs, ensure_ascii=False, indent=0,
                                   sort_keys=True) + "\n", encoding="utf-8")
    return {"total": len(expected), "written": written, "unchanged": unchanged,
            "removed": removed, "with_face": faces}


def main() -> None:
    # Partial: scripts/build_dashboard_data.py calls write_all() here and also
    # writes the seven derived data files. Running this alone leaves those
    # behind -- see the note in prerender.py.
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--refresh-world", action="store_true",
                    help="re-download assets/world.geo.json and exit")
    ap.add_argument("--no-headshots", action="store_true",
                    help="skip the portrait fetch (initials everywhere)")
    ap.add_argument("--limit", type=int, help="only the first N, for a quick look")
    ap.add_argument("--force", action="store_true",
                    help="ignore the signatures and redraw every card")
    args = ap.parse_args()
    if Image is None:
        sys.exit("Pillow is required:  pip install Pillow")
    if args.refresh_world:
        return refresh_world()
    players = json.loads(CAREERS.read_text(encoding="utf-8"))
    if args.limit:
        players = selected(players)[:args.limit]
    if args.force and SIGNATURES.exists():
        SIGNATURES.unlink()
    s = write_all(players, headshots=not args.no_headshots)
    print(f"player cards: {s['total']} total, {s['written']} written, "
          f"{s['unchanged']} unchanged, {s['removed']} removed, "
          f"{s['with_face']} with a real portrait")


if __name__ == "__main__":
    main()

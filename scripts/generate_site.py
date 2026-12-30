"""
Read every war in data/wars/ (a <slug>.json + <slug>.maps.yaml pair),
compute the ranking for each, and render the static site into docs/.

Usage: python3 scripts/generate_site.py
"""
import datetime
import glob
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import sys
from collections import defaultdict, Counter

sys.path.insert(0, os.path.dirname(__file__))
from ranking import compute_ranking
from maps_yaml import load_maps
from legacy_ranking import compute_legacy_ranking, load_legacy
import rosters as rosters_mod
import medals as medals_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WARS_DIR = os.path.join(ROOT, "data", "wars")
ASSETS_DIR = os.path.join(ROOT, "docs", "assets")  # shared by both guilds' pages
GUILD = medals_mod.GUILD  # "ljp" (the site's own guild: docs/) or "cabale" (La Cabale Psychopathe: docs/cabale/, rosters only); GUILD=cabale python3 scripts/generate_site.py
DOCS_DIR = os.path.join(ROOT, "docs") if GUILD == "ljp" else os.path.join(ROOT, "docs", GUILD)


def _assets_version():
    """Hash of every assets/* file's contents, used as a `?v=` cache-buster on
    <link>/<script> tags so browsers don't keep serving a stale cached CSS/JS
    file after we edit it (this bit us: chart-toggle.js changes weren't
    picked up by an already-open tab until a hard refresh)."""
    import hashlib

    assets_dir = ASSETS_DIR
    h = hashlib.sha256()
    if os.path.isdir(assets_dir):
        for name in sorted(os.listdir(assets_dir)):
            path = os.path.join(assets_dir, name)
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    h.update(f.read())
    return h.hexdigest()[:10]


ASSETS_VERSION = _assets_version()

OUR_GUILD = "Les Joyeux Psychopathes !"
# Shorter display form for the index page's header label (the in-game name
# above is the exact string used to match team data, kept separate so
# tightening it up cosmetically can't accidentally break that matching).
OUR_GUILD_LABEL = "Les Joyeux Psychos" if GUILD == "ljp" else "La Cabale Psychopathe"
GUILDS = (("ljp", "Les Joyeux Psychos"), ("cabale", "La Cabale Psychopathe"))  # the guilds of the home page's switch (folder, name)

COLS = [
    ("pts", "Points"), ("reussites", "Tokens"), ("buffs_pts", "Buffs"), ("map_pts", "Maps"),
    ("win", "Wins"), ("fail", "Fails"), ("miss", "Miss"), ("finish", "Finishes"),
    ("MS", "MS"), ("AP", "AP"), ("AA", "AA"), ("AR", "AR"), ("FP", "FP"), ("LP", "LP"),
    ("1600", "1600"), ("1400", "1400"), ("1200_1050", "1200(1050)"), ("1100_850", "1100(850)"), ("650-", "650-"),
]

TIER_POINTS = {"1600": 10, "1400": 8, "1200_1050": 7, "1100_850": 6, "650-": 5}


def compute_pts_breakdown(ps, hard_cols, easy_cols):
    """Split a player's total "pts" into the three sources that make it up:
    Réussites (tier points from wins/finishes), Buffs (MS + other zone
    buffs), and Map (hard/easy zone-clear bonus). Recomputed from the raw
    counts already stored on ps rather than tracked separately during
    ranking, so it stays in sync with the v4 formula automatically."""
    reussites = sum(TIER_POINTS[bucket] * ps.get(bucket, 0) for bucket in TIER_POINTS)
    buffs_pts = ps.get("MS", 0) * 2 + sum(ps.get(acr, 0) for acr in ("AP", "AA", "AR", "FP", "LP")) * 0.5
    map_pts = (
        sum(ps.get(f"hard{i}", 0) for i in range(1, len(hard_cols) + 1)) * 2
        + sum(ps.get(f"easy{i}", 0) for i in range(1, len(easy_cols) + 1)) * 0.5
    )
    return reussites, buffs_pts, map_pts

def _load_maps_db():
    """data/maps.json: boardId -> English name / image / difficulty for the
    guild war boards (the "maps"). Missing file just means no map images."""
    path = os.path.join(ROOT, "data", "maps.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        maps = json.load(f)["maps"]
    # the image's address carries its content's hash: a redrawn map is fetched again instead of served from the browser's cache
    import hashlib
    for m in maps.values():
        image = os.path.join(ROOT, "docs", m["image"])
        if os.path.isfile(image):
            with open(image, "rb") as f:
                m["image"] += "?v=" + hashlib.sha256(f.read()).hexdigest()[:8]
    return maps


MAPS_DB = _load_maps_db()


def _load_units_db():
    """data/units.json (see sync_units.py): unitId -> real name + portrait."""
    path = os.path.join(ROOT, "data", "units.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


UNITS_DB = _load_units_db()
MAP_BOARD_BY_NAME = {m["name"]: board for board, m in MAPS_DB.items()}
_HARD = ", ".join(m["name"] for m in MAPS_DB.values() if m.get("difficulty") == "hard")
_EASY = ", ".join(m["name"] for m in MAPS_DB.values() if m.get("difficulty") == "easy")
BAREME_EXPLAIN = (
    '<p class="raid-explain">Points par bataille selon son score : 1600 = 10 pts, 1400 = 8, 1200 / 1050 = 7, 1100 / 850 = 6, '
    '650 / 450 / 250 = 5, échec = 0. S\'y ajoutent, sur les victoires et finishs, +2 pts pour un buff de zone Medicae Station '
    '(+0,5 pt pour les autres buffs : AP, AA, AR, FP, LP) et un bonus de map : +2 pts pour ' + _HARD + ', +0,5 pt pour ' + _EASY + '</p>'
)


def round_pts(x):
    """Round to the nearest integer, rounding .5 up (not Python's banker's
    rounding) since points can land on a half-point from 0.5-pt buff bonuses."""
    return int(math.floor(x + 0.5))


def round_breakdown(total, parts):
    """Round a list of floats that exactly sum to `total` into integers that
    sum to exactly round_pts(total), using the largest-remainder method.
    Rounding each part independently (round_pts applied separately) can be
    off by +/-1 vs the displayed total, since round(a)+round(b) != round(a+b)
    in general -- this keeps the displayed breakdown columns (e.g. Tokens +
    Buffs + Maps) always adding up to the displayed Points column."""
    target = round_pts(total)
    floors = [math.floor(p) for p in parts]
    remainder = max(0, min(len(parts), target - sum(floors)))
    order = sorted(range(len(parts)), key=lambda i: parts[i] - floors[i], reverse=True)
    result = floors[:]
    for i in order[:remainder]:
        result[i] += 1
    return result


def value_to_bg(val, lo, hi):
    """Heat-map background for a table cell: ONE hue (the theme's --heat-rgb, the
    guild gold) whose opacity grows from `lo` to `hi` -- calm and readable in both
    themes, instead of the old blue->green->purple rainbow. Returns "" (no
    styling) when every row shares the same value, since there is nothing to
    gradient."""
    if hi <= lo:
        return ""
    t = max(0.0, min(1.0, (val - lo) / (hi - lo)))
    return f' style="background-color: rgba(var(--heat-rgb), {0.05 + 0.33 * t:.2f})"'


def find_team_idx(guilds, name):
    for idx, g in guilds.items():
        if g["name"] == name:
            return idx
    return None


def opponent_names(result, our_idx):
    return [g["name"] for idx, g in sorted(result["guilds"].items()) if idx != our_idx]


def discover_wars():
    wars = []
    for fname in sorted(os.listdir(WARS_DIR)):
        if not fname.endswith(".json") or fname.endswith((".legacy.json", ".extra.json")):
            continue
        slug = fname[:-len(".json")]
        json_path = os.path.join(WARS_DIR, fname)
        maps_path = os.path.join(WARS_DIR, slug + ".maps.yaml")
        maps = load_maps(maps_path) if os.path.exists(maps_path) else {"hard": {}, "easy": {}}
        extra_path = os.path.join(WARS_DIR, slug + ".extra.json")
        extra = json.load(open(extra_path, encoding="utf-8")) if os.path.exists(extra_path) else None
        wars.append((slug, json_path, maps, extra))
    return wars


def discover_legacy_wars():
    wars = []
    for fname in sorted(os.listdir(WARS_DIR)):
        if not fname.endswith(".legacy.json"):
            continue
        slug = fname[:-len(".legacy.json")]
        wars.append((slug, os.path.join(WARS_DIR, fname)))
    return wars


def html_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


GRADIENT_COLS = ("pts", "reussites", "buffs_pts", "map_pts")


PLAYER_SLUGS = {}  # uid -> roster page slug of every current member (filled in main); only members have a page to open


def gone(uid):
    """A former member of ours (no roster any more: no API key). Display only: their data stays and still counts in the team's totals, but the war statistics do not list them."""
    return bool(PLAYER_SLUGS) and uid not in PLAYER_SLUGS




def player_row_attrs(uid, prefix):
    """Attributes that make a table row open the player's page (row-link.js): the same whole-row click as the Joueurs list.
    Rows of players without a page (adversaries, former members) stay plain."""
    slug = PLAYER_SLUGS.get(uid)
    return f' data-href="{prefix}joueurs/{slug}.html" tabindex="0"' if slug else ""


def name_cell(uid, name, prefix):
    """The player's name in a table: the same pill as the Joueurs list (fill and rounded corners, no visible border) leading to
    their page; plain text for people without a page (adversaries, former members)."""
    slug = PLAYER_SLUGS.get(uid)
    if not slug:  # no page (no API key, former member, adversary): the same pill so the names line up, clicking opens nothing
        return f'<td><span class="chip player-btn ex-pill">{html_escape(name)}</span></td>'
    return f'<td><a class="chip player-btn" href="{prefix}joueurs/{slug}.html">{html_escape(name)}</a></td>'


def render_table(rows, hard_cols, easy_cols, attacks=False):
    headers = ["Joueur"] + [label for _, label in COLS]
    headers += [name for _, name in hard_cols] + [name for _, name in easy_cols]
    atk = " data-war-atk" if attacks else ""  # with the war's attack data on the page, every cell but # and Joueur opens the player's attacks (war-attacks.js)
    thead = '<th class="rk">#</th>' + "".join(f"<th>{html_escape(h)}</th>" for h in headers)

    # First pass: compute the rounded pts/réussites/buffs/map values for every
    # row so the gradient's low/high bounds are known before rendering cells.
    computed = []
    for pname, ps, uid in rows:
        reussites, buffs_pts, map_pts = compute_pts_breakdown(ps, hard_cols, easy_cols)
        reussites_i, buffs_pts_i, map_pts_i = round_breakdown(ps["pts"], [reussites, buffs_pts, map_pts])
        breakdown = {
            "pts": round_pts(ps["pts"]),
            "reussites": reussites_i,
            "buffs_pts": buffs_pts_i,
            "map_pts": map_pts_i,
        }
        computed.append((pname, ps, breakdown, uid))

    bounds = {
        key: (min(b[key] for _, _, b, _ in computed), max(b[key] for _, _, b, _ in computed))
        for key in GRADIENT_COLS
    } if computed else {}

    body_rows = []
    for rank, (pname, ps, breakdown, uid) in enumerate(computed, 1):
        cells = [f'<td class="rk">{rank}</td>', name_cell(uid, pname, "../")]
        for key, _label in COLS:
            if key in breakdown:
                val = breakdown[key]
                lo, hi = bounds[key]
                cells.append(f"<td{value_to_bg(val, lo, hi)}{atk}>{val}</td>")
            else:
                cells.append(f"<td{atk}>{ps[key]}</td>")
        for i in range(1, len(hard_cols) + 1):
            cells.append(f"<td{atk}>{ps.get(f'hard{i}', 0)}</td>")
        for i in range(1, len(easy_cols) + 1):
            cells.append(f"<td{atk}>{ps.get(f'easy{i}', 0)}</td>")
        body_rows.append(f'<tr{player_row_attrs(uid, "../")} data-uid="{uid}">' + "".join(cells) + "</tr>")

    return f"""<div class="table-scroll"><table class="sortable">
  <thead><tr>{thead}</tr></thead>
  <tbody>{''.join(body_rows)}</tbody>
</table></div>"""


def render_result_badge(outcome, date_str=None):
    if outcome not in ("win", "loss"):
        return ""
    cls = "result-badge is-win" if outcome == "win" else "result-badge is-loss"
    label = "Victoire" if outcome == "win" else "D&eacute;faite"
    date_html = f'<span class="result-badge-date">{html_escape(date_str)}</span>' if date_str else ""
    return f'<p class="{cls}">{label}{date_html}</p>'


def render_history_table(wars_subset):
    """wars_subset: list of war dicts (with 'slug' and 'result'), already in
    chronological order. Renders a Joueur x war-columns table plus a
    Moyenne column, restricted to players who were on OUR_GUILD's team in
    that war. Rows stay sorted by total points even though that column
    itself isn't shown (a fairer ranking than sorting by Moyenne alone,
    which would let a single lucky war outrank a long, consistent record)."""
    history = defaultdict(dict)  # uid -> {slug: pts}
    display_names = {}
    header_labels = {}
    for w in wars_subset:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        header_labels[w["slug"]] = ", ".join(opponent_names(result, our_idx)) or w["slug"]
        for uid, ps in result["player_stats"].items():
            if ps["team"] != our_idx or gone(uid):
                continue
            history[uid][w["slug"]] = ps["pts"]
            display_names[uid] = result["players"].get(uid, {}).get("displayName", uid)

    thead_cells = ['<th class="rk">#</th>', "<th>Joueur</th>", "<th>Moyenne</th>"]  # the Moyenne comes first, then one column per war
    for w in wars_subset:
        thead_cells.append(f'<th data-href="../wars/{w["slug"]}.html">{html_escape(header_labels[w["slug"]])}</th>')  # a click in the column opens the war
    thead = "".join(thead_cells)

    totals = {uid: sum(per_war.values()) for uid, per_war in history.items()}
    averages = {uid: totals[uid] / len(history[uid]) for uid in history}
    rounded_avg = {uid: round_pts(v) for uid, v in averages.items()}
    avg_lo, avg_hi = (min(rounded_avg.values()), max(rounded_avg.values())) if rounded_avg else (0, 0)

    # Each war column gets its own gradient bounds, same idea as the index
    # season-average table's per-column gradient (see render_season_average_table)
    # rather than one shared scale -- a player's score in one war doesn't
    # live on the same range as another war entirely.
    war_values = {}
    war_bounds = {}
    for w in wars_subset:
        vals = {uid: round_pts(per_war[w["slug"]]) for uid, per_war in history.items() if w["slug"] in per_war}
        war_values[w["slug"]] = vals
        war_bounds[w["slug"]] = (min(vals.values()), max(vals.values())) if vals else (0, 0)

    body_rows = []
    for rank, uid in enumerate(sorted(history, key=lambda u: -totals[u]), 1):
        cells = [f'<td class="rk">{rank}</td>', name_cell(uid, display_names[uid], "../"),
                 f"<td{value_to_bg(rounded_avg[uid], avg_lo, avg_hi)}>{rounded_avg[uid]}</td>"]
        for w in wars_subset:
            val = war_values[w["slug"]].get(uid)
            if val is None:
                cells.append("<td>-</td>")
            else:
                lo, hi = war_bounds[w["slug"]]
                cells.append(f"<td{value_to_bg(val, lo, hi)}>{val}</td>")
        body_rows.append(f"<tr{player_row_attrs(uid, '../')}>" + "".join(cells) + "</tr>")

    return f"""<div class="table-scroll"><table class="sortable">
  <thead><tr>{thead}</tr></thead>
  <tbody>{''.join(body_rows)}</tbody>
</table></div>"""


def compute_wars_averages(wars_subset):
    """uid -> average points across wars_subset (OUR_GUILD's team only), plus
    display names, a "win_rate" ((wins + finishes) / all 10 tokens per war,
    i.e. (win+finish) / (win+finish+fail+miss) -- a literal "chance of
    getting a positive outcome (win or finish) out of every token available",
    counting an unused token (miss) as a negative outcome just like a fail;
    see compute_season_averages for why this replaced the old fails-vs-wins
    "efficience" ratio), and the Tokens/Buffs/Maps point averages (column-wise
    sums of the same breakdown shown in the per-war tables, divided by the
    number of wars where that player's score was counted -- same denominator
    as the points average for Tokens/Buffs, but a separate denominator for
    Maps: legacy wars (see legacy_ranking.py) have no hard_cols/easy_cols at
    all -- the map bonus is unrecoverable from their hand-transcribed source,
    not legitimately zero -- so counting them here would understate the
    average instead of just excluding wars where the metric genuinely
    couldn't be scored."""
    history = defaultdict(list)
    win_fail_finish_miss = defaultdict(lambda: [0, 0, 0, 0])
    tokens, buffs, maps_ = defaultdict(float), defaultdict(float), defaultdict(float)
    maps_counts = defaultdict(int)
    display_names = {}
    for w in wars_subset:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        hard_cols, easy_cols = result["hard_cols"], result["easy_cols"]
        maps_scored = bool(hard_cols or easy_cols)
        for uid, ps in result["player_stats"].items():
            if ps["team"] != our_idx or gone(uid):
                continue
            history[uid].append(ps["pts"])
            wffm = win_fail_finish_miss[uid]
            wffm[0] += ps["win"]
            wffm[1] += ps["fail"]
            wffm[2] += ps["finish"]
            wffm[3] += ps["miss"]
            reussites, buffs_pts, map_pts = compute_pts_breakdown(ps, hard_cols, easy_cols)
            tokens[uid] += reussites
            buffs[uid] += buffs_pts
            if maps_scored:
                maps_[uid] += map_pts
                maps_counts[uid] += 1
            display_names[uid] = result["players"].get(uid, {}).get("displayName", uid)
    averages = {uid: sum(pts) / len(pts) for uid, pts in history.items()}
    tokens = {uid: v / len(history[uid]) for uid, v in tokens.items()}
    buffs = {uid: v / len(history[uid]) for uid, v in buffs.items()}
    maps_ = {uid: v / maps_counts[uid] for uid, v in maps_.items() if maps_counts[uid]}
    win_rate = {
        uid: ((win + finish) / (win + fail + finish + miss) if (win + fail + finish + miss) > 0 else 0.0)
        for uid, (win, fail, finish, miss) in win_fail_finish_miss.items()
    }
    return display_names, averages, win_rate, tokens, buffs, maps_


PAGE_TEMPLATE = """<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%230d1014'/%3E%3Cpath d='M16 6l8 10-8 10-8-10z' fill='%23{icon_color}'/%3E%3C/svg%3E">
<link rel="stylesheet" href="{asset_prefix}assets/style.css?v={v}">
{head_extra}</head>
<body data-page="{page}" data-bg="{bg}" data-subrow="{subrow}" data-guild="{guild}">
{topbar}
<header><div class="breadcrumb" id="breadcrumb">{back_link}</div><div id="title-row">{title_icon}<h1 id="page-title" class="{title_class}">{title}</h1><div id="header-action">{header_action}</div></div><div id="header-extra">{header_extra}</div></header>
<main>
{body}
</main>
<script src="{asset_prefix}assets/zone-tier.js?v={v}"></script>
<script src="{asset_prefix}assets/sort-table.js?v={v}"></script>
<script src="{asset_prefix}assets/chart-toggle.js?v={v}"></script>
<script src="{asset_prefix}assets/topnav.js?v={v}"></script>
<script src="{asset_prefix}assets/profile.js?v={v}"></script>
<script src="{asset_prefix}assets/timeline-filter.js?v={v}"></script>
<script src="{asset_prefix}assets/defense-filter.js?v={v}"></script>
<script src="{asset_prefix}assets/attacks-table.js?v={v}"></script>
<script src="{asset_prefix}assets/roster.js?v={v}"></script>
<script src="{asset_prefix}assets/placement.js?v={v}"></script>
<script src="{asset_prefix}assets/metas.js?v={v}"></script>
<script src="{asset_prefix}assets/opp-filter.js?v={v}"></script>
<script src="{asset_prefix}assets/chip-scroll.js?v={v}"></script>
<script src="{asset_prefix}assets/row-link.js?v={v}"></script>
<script src="{asset_prefix}assets/drag-scroll.js?v={v}"></script>
<script src="{asset_prefix}assets/raid-attacks.js?v={v}"></script>
<script src="{asset_prefix}assets/war-attacks.js?v={v}"></script>
</body>
</html>"""


NAV_SEASONS = {"raid": [], "war": []}  # season numbers (latest first) shown in the second menu row; filled in main()
NAV_WARS = {}  # war season -> [(slug, label, outcome)] in fight order: the third menu row of the season's pages; filled in main()
NAV_SECTION = {"home": None, "ranking": "war", "strategy": "war", "sim": "war", "defenses": "war", "raid": "raid", "boss": "raid", "metas": "raid", "rsim": "raid", "players": "players", "profile": None, "next": "raid"}
if GUILD != "ljp":  # the second guild has no raid / war history: no second menu row, its three pages are in the top row
    NAV_SECTION = {"home": None, "next": "next", "metas": "metas", "players": "players", "profile": None}


def render_topbar(prefix, active, sub=None, wars=None):
    """Sticky top bar shared by every page. First row: Raid / War / Joueurs. Second row (Raid and War pages only): that section's
    own pages -- Boss resp. Stratégie, then its seasons latest first. `active` is the page kind (see NAV_SECTION), `sub` the
    season item to highlight ("raid-113", "war-28"); `wars` = (season, slug | None) adds a third row with that season's wars (slug = the one to highlight);
    the rows scroll sideways when they do not fit.
    """
    section = NAV_SECTION.get(active, "war")

    def link(href, label, on):
        attr = ' class="active"' if on else ""
        return f'<a{attr} href="{prefix}{href}">{label}</a>'

    if GUILD == "ljp":
        top_items = (("raid", "raid.html", "Raid"), ("war", "war.html", "War"), ("players", "joueurs.html", "Joueurs"))
    else:
        top_items = (("next", "saison-prochaine.html", 'Saisons'),
                     ("metas", "metas.html", "Métas"), ("players", "joueurs.html", "Joueurs"))
    top = "".join(link(href, label, key == section) for key, href, label in top_items)
    sub_html = ""
    if section == "raid":
        first = ([("rsim", "raid-simulation.html", "Simulation")] if RAID_SIMULATION else []) + [("next", "saison-prochaine.html", 'Saisons'), ("metas", "metas.html", "Métas")]
        seasons = [(f"raid-{n}", f"raid/{n}.html", f"S{n}") for n in NAV_SEASONS["raid"]]
    elif section == "war":
        first = [("sim", "simulation.html", "Simulation"), ("strategy", "strategie.html", "Attaques"), ("defenses", "defenses.html", "Défenses")]
        seasons = [(f"war-{n}", f"seasons/{n}.html", f"S{n}") for n in NAV_SEASONS["war"]]
    else:
        first = seasons = []
    if first:
        cur = active if active in ("next", "boss", "metas", "strategy", "defenses", "sim", "rsim") else sub
        items = "".join(link(href, label, key == cur) for key, href, label in first)
        if seasons:
            items += '<span class="topsub-sep" aria-hidden="true"></span>'
            items += "".join(link(href, label, key == cur) for key, href, label in seasons)
        sub_html = f'<div class="topsub"><div class="topsub-inner">{items}</div></div>'
    if wars and NAV_WARS.get(wars[0]):
        w3 = "".join(
            f'<a{" class=active" if slug == wars[1] else ""} href="{prefix}wars/{slug}.html">{html_escape(label)}</a>'
            for slug, label, _outcome in NAV_WARS[wars[0]])
        sub_html += f'<div class="topsub topsub3"><div class="topsub-inner">{w3}</div></div>'

    return (
        '<nav class="topbar"><div class="topbar-inner">'
        f'<a class="brand" href="{prefix}index.html"><span class="brand-mark"></span>'
        f'<span class="brand-name">{html_escape(OUR_GUILD_LABEL)}</span></a>'
        f'<div class="topnav">{top}</div>'
        f'</div>{sub_html}</nav>'
    )


def linkify_rows(html):
    """Makes every cell of a clickable table row a real link (see player_row_attrs): the cell leads to its column head's page when the head has a
    data-href (a season, a war, a boss), to the player's page otherwise. The browser then shows the address when the pointer is anywhere on the
    row, exactly as for a name pill; the link is stretched over its cell by CSS (a.cl). Cells that already hold a link or a button are left alone."""
    def table(m):
        t = m.group(0)
        heads = []  # the href of each column head of the first head row (None = not a link column)
        first = re.search(r"<thead>.*?<tr\b.*?</tr>", t, re.S)
        if first:
            heads = [(re.search(r'data-href="([^"]*)"', th) or [None, None])[1] for th in re.findall(r"<th\b[^>]*>", first.group(0))]

        def row(rm):
            r = rm.group(0)
            href = re.match(r'<tr\b[^>]*\bdata-href="([^"]*)"', r)
            if not href or "colspan" in r:
                return r
            idx = [-1]

            def cell(cm):
                idx[0] += 1
                if "<a " in cm.group(2) or "<button" in cm.group(2) or "data-atk" in cm.group(1) or "data-war-atk" in cm.group(1) or "data-score" in cm.group(1):  # (data-atk / data-score cells open a dialog, see raid-attacks.js)
                    return cm.group(0)
                target = heads[idx[0]] if idx[0] < len(heads) and heads[idx[0]] else href.group(1)
                return f'{cm.group(1)}<a class="cl" href="{target}" tabindex="-1">{cm.group(2)}</a></td>'

            return re.sub(r"(<td\b[^>]*>)(.*?)</td>", cell, r, flags=re.S)

        return re.sub(r"<tr\b.*?</tr>", row, t, flags=re.S)

    return re.sub(r"<table\b.*?</table>", table, html, flags=re.S)


def render_page(nav_active="ranking", **kw):
    """PAGE_TEMPLATE.format with the top bar (needs asset_prefix) filled in."""
    kw["topbar"] = render_topbar(kw["asset_prefix"], nav_active, kw.get("nav_sub"), kw.get("nav_wars"))
    if "body" in kw:
        kw["body"] = linkify_rows(kw["body"])
    kw["subrow"] = "1" if NAV_SECTION.get(nav_active, "war") in ("raid", "war") else "0"  # does the topbar have its second row?
    kw["page"] = kw.pop("page_kind", nav_active)  # data-page of <body> (CSS hooks); defaults to the menu entry
    kw.setdefault("title_icon", "")  # optional icon left of the title (boss pages)
    kw.setdefault("head_extra", "")  # extra <head> lines (the link preview of a replay page)
    kw.setdefault("icon_color", "f2b134" if GUILD == "ljp" else "d77bff")  # the favicon's diamond: the guild's accent colour
    kw.setdefault("guild", GUILD)  # data-guild of <body>: the colour theme (style.css) and the profile's storage (profile.js)
    kw.setdefault("bg", "")  # Joueurs pages: which event banner (0-3) sits behind the page, see style.css
    return PAGE_TEMPLATE.format(**kw)


ARROW_LEFT = (
    '<svg class="arrow" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5M12 19l-7-7 7-7"/></svg>'
)
ARROW_RIGHT = (
    '<svg class="arrow" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M12 5l7 7-7 7"/></svg>'
)


def strategy_button(href):
    """The prominent "Stratégie" button next to the H1 (see #header-action in style.css)."""
    return f'<a class="strategy-btn" href="{href}">Attaques{ARROW_RIGHT}</a>'


def guild_crumb():
    """The guild's name above the title of the section's landing pages (War, Raid, Joueurs): same look as a breadcrumb, not a link."""
    return f'<span class="breadcrumb-label">{html_escape(OUR_GUILD_LABEL)}</span>'


def raid_back():
    """Back link of the Métas / Saison prochaine pages: the Raid page for the main guild, the guild's name for the one without raid pages."""
    return back_link_html("raid.html", "Raid") if GUILD == "ljp" else guild_crumb()


def back_link_html(href, label):
    if not href:
        return ""
    return f'<a href="{href}">{ARROW_LEFT}{html_escape(label)}</a>'


def guild_rows(result, team_idx):
    players = result["players"]
    player_stats = result["player_stats"]
    rows = [
        (players.get(uid, {}).get("displayName", uid), ps, uid)
        for uid, ps in player_stats.items() if ps["team"] == team_idx
    ]
    rows.sort(key=lambda x: -x[1]["pts"])
    return rows


def compute_ms_milestones(result, our_idx):
    """Timeline markers for the war-page Chronologie chart (see
    render_timeline_svg): when OUR attacks fully removed the enemy's
    MedicaeStation healing buff for the first time ("R1:postmed" -- the
    later of the two enemy MS zones' first zoneDestroyed credited to us),
    when we finished clearing all 15 of the enemy's zones for the first
    time ("R2" -- our own `wipeout` event, the literal in-game signal that a
    full pass just completed), and the same postmed moment for the second
    pass ("R2:postmed"). Zones respawn individually (confirmed against real
    war data: a given zone's 2nd fall can land before some other zone has
    even had its 1st), so there is no single war-wide "round" timestamp in
    the raw log -- R1/R2 only make sense per-zone here, tracked via each MS
    zone's own fall order, attack-only (whose zones WE destroyed, not the
    other way around, per the user's scoping).

    Returns a list of 0-3 {"key", "label", "sublabel", "createdOn"} dicts,
    one per milestone actually reached before the war ended -- e.g. a war
    where we re-destroy only one of the two enemy MS zones a second time
    before the war ends correctly omits "R2:postmed" entirely."""
    ms_falls = defaultdict(list)
    for zd in result["zone_destroyed"]:
        if zd["team"] == our_idx and zd["zone_type"] in ("MedicaeStation1", "MedicaeStation2"):
            ms_falls[zd["zone_type"]].append(zd)
    for falls in ms_falls.values():
        falls.sort(key=lambda z: z["createdOn"])

    def postmed_milestone(key, label, fall_index):
        entries = []
        for zt in ("MedicaeStation1", "MedicaeStation2"):
            falls = ms_falls.get(zt, [])
            if len(falls) <= fall_index:
                return None
            entries.append(falls[fall_index])
        # `fails` on each zone_destroyed entry is our team's CUMULATIVE fail
        # count since war start (see ranking.py), the same running total
        # `wipeout.fails` below reads from -- so the later of the two MS
        # falls already carries the up-to-date total; no summing across the
        # two zones (that would double-count everything before the earlier
        # of the two falls).
        later = max(entries, key=lambda e: e["createdOn"])
        return {
            "key": key, "label": label, "sublabel": f"{later['fails']} fails",
            "createdOn": later["createdOn"], "fails": later["fails"],
        }

    milestones = []

    r1 = postmed_milestone("r1_postmed", "R1:postmed", 0)
    if r1:
        milestones.append(r1)

    our_wipeouts = sorted(
        (w for w in result["wipeouts"] if w["team"] == our_idx), key=lambda w: w["createdOn"]
    )
    r2 = None
    if our_wipeouts:
        w = our_wipeouts[0]
        r2 = {"key": "r2", "label": "R2", "sublabel": f"{w['fails']} fails", "createdOn": w["createdOn"], "fails": w["fails"]}
    else:
        # Fallback for a war that ends before our own `wipeout` fires: the
        # 15th zone we've destroyed ourselves (any zone type, not just MS)
        # already carries the cumulative fail count up to that exact moment,
        # same running total as above -- no summing needed here either.
        ours = sorted(
            (zd for zd in result["zone_destroyed"] if zd["team"] == our_idx), key=lambda z: z["createdOn"]
        )
        if len(ours) >= 15:
            fifteenth = ours[14]
            r2 = {
                "key": "r2", "label": "R2", "sublabel": f"{fifteenth['fails']} fails",
                "createdOn": fifteenth["createdOn"], "fails": fifteenth["fails"],
            }
    if r2:
        milestones.append(r2)

    r2_postmed = postmed_milestone("r2_postmed", "R2:postmed", 1)
    if r2_postmed:
        milestones.append(r2_postmed)

    return milestones


TIMELINE_PX_PER_HOUR = 30  # fits a typical laptop screen width without horizontal scrolling
TIMELINE_LEFT_PAD = 12
TIMELINE_CHART_H = 220
TIMELINE_MILESTONE_ZONE_H = 40  # reserved space above the curve for milestone label+time+sublabel, see render_activity_curve_svg
TIMELINE_BOTTOM_PAD = 40
MS_PER_HOUR = 3600 * 1000


def _timeline_domain(battle_events, milestones):
    """(sorted events, t_min, t_max) for the Chronologie chart -- the domain
    is just our own first-to-last battle timestamp (plus any milestone
    outside that span), NOT the full war_start/war_end log span: that
    includes the pre-battle prep phase (zone claims, target marks), which on
    a real war left a many-hour dead zone before the first plotted point."""
    events = sorted(battle_events, key=lambda e: e["createdOn"])
    t_min = events[0]["createdOn"]
    t_max = events[-1]["createdOn"]
    for m in milestones:
        t_min = min(t_min, m["createdOn"])
        t_max = max(t_max, m["createdOn"])
    if t_max <= t_min:
        t_max = t_min + 1
    return events, t_min, t_max


def _gaussian_smooth(values, sigma):
    """Simple discrete gaussian-kernel smoothing, pure Python (no numpy
    dependency in this project) -- turns a jagged per-hour attack count into
    a curve with gentle bump-shaped rises/falls instead of a staircase."""
    radius = max(1, round(sigma * 3))
    kernel = [math.exp(-0.5 * (i / sigma) ** 2) for i in range(-radius, radius + 1)]
    ksum = sum(kernel)
    kernel = [k / ksum for k in kernel]
    n = len(values)
    out = []
    for i in range(n):
        total = 0.0
        for j, k in enumerate(kernel):
            idx = i + j - radius
            if 0 <= idx < n:
                total += values[idx] * k
        out.append(total)
    return out


def aggregate_relative_battle_events(wars):
    """Merge OUR battle_events across multiple wars (see render_season_page/
    render_index) onto one shared X axis: hours since THAT war's own first
    battle, rather than real calendar time -- meaningless once wars from
    different days/seasons are combined. Only non-legacy wars contribute
    (legacy has no battle_events at all, see legacy_ranking.py). Returns
    (events, display_names); events' "createdOn" is relative ms from 0."""
    events = []
    display_names = {}
    for w in wars:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        our_events = [e for e in result["battle_events"] if e["team"] == our_idx]
        if not our_events:
            continue
        t0 = min(e["createdOn"] for e in our_events)
        for e in our_events:
            events.append({"uid": e["uid"], "createdOn": e["createdOn"] - t0, "fail": bool(e.get("fail"))})
        for uid, p in result["players"].items():
            display_names.setdefault(uid, p.get("displayName", uid))
    return events, display_names


def _n_event_wars(wars):
    """How many of these wars have battles of ours (the divisor of the aggregated Chronologie curve)."""
    n = 0
    for w in wars:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        if any(e["team"] == our_idx for e in result["battle_events"]):
            n += 1
    return max(1, n)


def aggregate_ms_milestones(wars):
    """Average R1:postmed/R2/R2:postmed/Fin across every war in scope
    (season or global, see render_season_page/render_index) for the
    aggregated relative-time Chronologie chart. Each war's own milestone
    (see compute_ms_milestones, and the "Fin" one built the same way
    render_war_page does from that war's own last battle_events entry) is
    converted to hours-since-that-war's-own-first-battle -- the same basis
    aggregate_relative_battle_events uses -- before averaging, so wars
    starting on different days combine correctly. Only wars that actually
    reached a given milestone contribute to its average; a milestone is
    left out entirely if no war in scope ever reached it (e.g. R2:postmed
    when nobody fully re-cleared the enemy a 2nd time before their war
    ended) -- "Fin" itself is always reached by every war with battles, so
    it's only ever missing if no war in scope has any battle_events at all."""
    by_key = defaultdict(list)  # key -> list of (relative_hours, fails)
    labels = {}
    for w in wars:
        result = w["result"]
        if not result["battle_events"]:
            continue
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        our_events = [e for e in result["battle_events"] if e["team"] == our_idx]
        if not our_events:
            continue
        t0 = min(e["createdOn"] for e in our_events)
        for m in compute_ms_milestones(result, our_idx):
            hours = (m["createdOn"] - t0) / MS_PER_HOUR
            by_key[m["key"]].append((hours, m["fails"]))
            labels[m["key"]] = m["label"]

        last_event = max(our_events, key=lambda e: e["createdOn"])
        fin_hours = (last_event["createdOn"] - t0) / MS_PER_HOUR
        by_key["fin"].append((fin_hours, last_event["fails_so_far"]))
        labels["fin"] = "Fin"

    milestones = []
    for key in ("r1_postmed", "r2", "r2_postmed", "fin"):
        entries = by_key.get(key)
        if not entries:
            continue
        avg_hours = sum(h for h, _ in entries) / len(entries)
        avg_fails = round(sum(f for _, f in entries) / len(entries))
        milestones.append({
            "key": key, "label": labels[key], "sublabel": f"{avg_fails} fails (moy.)",
            "createdOn": avg_hours * MS_PER_HOUR,
        })
    return milestones


def render_activity_curve_svg(battle_events, milestones, relative=False, n_wars=1):
    """The "Chronologie" chart (war/season/index pages, see render_war_page/
    render_season_page/render_index): a smoothed density curve of attack
    VOLUME (how many of our battles landed in each 1h slice), gaussian-
    smoothed so the natural ebb and flow of attack activity (evening
    spikes, overnight lulls) reads as a handful of gentle bumps instead of a
    jagged staircase -- an "aperçu", not a precise per-battle count.

    Every battle also gets a thin vertical data-uid line, hidden by default
    (see .timeline-player-mark in style.css), so the player chip row above
    the chart (timeline-filter.js) can reveal exactly when one selected
    player's own tokens were played, overlaid on the aggregate curve.

    relative=False (war pages): X is real clock time; milestones (see
    compute_ms_milestones) are dashed lines labeled with the milestone name,
    its clock time, and its fail count, all drawn in a dedicated label band
    above the curve (TIMELINE_MILESTONE_ZONE_H) so the text never overlaps
    the curve/marks below it.
    relative=True (season/index, aggregating multiple wars onto one axis via
    aggregate_relative_battle_events): X is hours-since-that-war's-own-start;
    milestones are always empty here (per-war-specific, doesn't aggregate
    across wars), so the reserved label band shrinks to a small margin."""
    if not battle_events:
        return ""

    events, t_min, t_max = _timeline_domain(battle_events, milestones)
    hours_span = (t_max - t_min) / MS_PER_HOUR

    # relative (season / War pages): same frame as a war page's chart -- y axis with gridlines, one tick row of failed tokens under the plot
    left_pad = WAR_CHART_LEFT_PAD if relative else TIMELINE_LEFT_PAD
    chart_h, bottom_pad = TIMELINE_CHART_H, (62 if relative else TIMELINE_BOTTOM_PAD)
    top_pad = TIMELINE_MILESTONE_ZONE_H if milestones else 16
    chart_w = max(200.0, TIMELINE_PX_PER_HOUR * hours_span)
    plot_right = left_pad + chart_w
    # Extra blank margin past the last plotted point -- the "Fin" milestone
    # (see render_war_page) always lands exactly at t_max, and its
    # text-anchor:middle label would otherwise clip past the SVG's own
    # right edge since there's nothing beyond that last point to center on.
    width = plot_right + 50
    baseline_y = top_pad + chart_h
    height = baseline_y + bottom_pad

    def x_of(ts):
        return left_pad + (ts - t_min) / (t_max - t_min) * chart_w

    num_buckets = max(1, math.ceil(hours_span))
    counts = [0] * num_buckets
    for e in events:
        idx = min(num_buckets - 1, int((e["createdOn"] - t_min) / MS_PER_HOUR))
        counts[idx] += 1
    smoothed = _gaussian_smooth(counts, sigma=1.2)
    if relative:  # attacks per hour, per war
        smoothed = [v / max(1, n_wars) for v in smoothed]
    max_val = max(smoothed) if smoothed else 0
    y_step = _nice_step(max_val, 4) if relative and max_val > 0 else 0
    y_top = max(y_step, math.ceil(max_val / y_step) * y_step) if y_step else max_val

    def y_of(v):
        return baseline_y if y_top <= 0 else baseline_y - (v / y_top) * chart_h

    points = [
        (x_of(t_min + (i + 0.5) * MS_PER_HOUR), y_of(v))
        for i, v in enumerate(smoothed)
    ]

    axis = [
        f'<line class="timeline-axis-line" x1="{left_pad:.1f}" y1="{baseline_y:.1f}" x2="{plot_right:.1f}" y2="{baseline_y:.1f}"/>'
    ]
    if relative:
        v = 0
        while y_step and v <= y_top + 1e-9:
            gy = y_of(v)
            axis.append(f'<line class="timeline-axis-line" x1="{left_pad:.1f}" y1="{gy:.1f}" x2="{plot_right:.1f}" y2="{gy:.1f}"/>')
            axis.append(f'<text x="{left_pad - 6:.1f}" y="{gy + 3:.1f}" class="chart-axis-label">{v:g}</text>')
            v += y_step
        # No clock to align ticks to -- just every 6h from the shared t_min=0.
        tick_ms = 0
        while tick_ms <= t_max:
            tx = x_of(tick_ms)
            axis.append(
                f'<line class="timeline-axis-line" x1="{tx:.1f}" y1="{top_pad:.1f}" x2="{tx:.1f}" y2="{baseline_y:.1f}"/>'
            )
            axis.append(
                f'<text x="{tx:.1f}" y="{baseline_y + 16:.1f}" class="chart-axis-label timeline-axis-label">'
                f'+{round(tick_ms / MS_PER_HOUR)}h</text>'
            )
            tick_ms += 6 * MS_PER_HOUR
    else:
        # Aligned to round clock hours (00/06/12/18) rather than an arbitrary
        # offset from t_min, so labels read as real times ("27/09 12h").
        first_tick_dt = datetime.datetime.fromtimestamp(t_min / 1000).replace(minute=0, second=0, microsecond=0)
        while first_tick_dt.hour % 6 != 0:
            first_tick_dt += datetime.timedelta(hours=1)
        tick_dt = first_tick_dt
        while tick_dt.timestamp() * 1000 <= t_max:
            tx = x_of(tick_dt.timestamp() * 1000)
            if left_pad <= tx <= width:
                axis.append(
                    f'<line class="timeline-axis-line" x1="{tx:.1f}" y1="{top_pad:.1f}" x2="{tx:.1f}" y2="{baseline_y:.1f}"/>'
                )
                axis.append(
                    # A CSS class, not the text-anchor="middle" presentation attribute
                    # -- presentation attributes lose to any stylesheet rule (0
                    # specificity), and .chart-axis-label already sets text-anchor:end
                    # for the y-axis labels above, which would silently win over an
                    # inline attribute here too.
                    f'<text x="{tx:.1f}" y="{baseline_y + 16:.1f}" class="chart-axis-label timeline-axis-label">'
                    f'{tick_dt.strftime("%d/%m %Hh")}</text>'
                )
            tick_dt += datetime.timedelta(hours=6)

    player_marks = []
    for e in events:
        x = x_of(e["createdOn"])
        player_marks.append(
            f'<line class="timeline-player-mark" data-uid="{e["uid"]}" x1="{x:.1f}" y1="{top_pad:.1f}" '
            f'x2="{x:.1f}" y2="{baseline_y:.1f}"/>'
        )

    milestone_els = []
    for m in milestones:
        mx = x_of(m["createdOn"])
        # In relative mode createdOn is ms-since-start, not a real epoch
        # timestamp (see aggregate_ms_milestones) -- fromtimestamp() on that
        # would print a bogus 1970 date, so show "+Xh" instead, matching the
        # x-axis's own tick format in that mode.
        time_str = (
            f"+{m['createdOn'] / MS_PER_HOUR:.0f}h" if relative
            else datetime.datetime.fromtimestamp(m["createdOn"] / 1000).strftime("%Hh%M")
        )
        # Starts below the label+sublabel text (not at the very top of the
        # reserved label zone) so the dashed line never runs behind/through
        # the text itself.
        milestone_els.append(
            f'<line class="timeline-milestone-line" x1="{mx:.1f}" y1="36" x2="{mx:.1f}" y2="{baseline_y:.1f}"/>'
        )
        milestone_els.append(
            f'<text x="{mx:.1f}" y="18" class="timeline-milestone-label">'
            f'{html_escape(m["label"])} · {time_str}</text>'
        )
        milestone_els.append(
            f'<text x="{mx:.1f}" y="31" class="timeline-milestone-sublabel">{html_escape(m["sublabel"])}</text>'
        )

    line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    area_pts = f"{left_pad:.1f},{baseline_y:.1f} {line_pts} {plot_right:.1f},{baseline_y:.1f}"

    fail_row = ""
    if relative:  # every failed token of every war, so the dense stretches read as a darker band (like a war page's "Fails" row)
        fy = baseline_y + 24
        mid = fy + 5
        fail_row = (
            f'<text x="{left_pad - 10:.1f}" y="{mid:.1f}" class="chart-axis-label timeline-axis-label" '
            f'transform="rotate(-90 {left_pad - 10:.1f} {mid:.1f})" dominant-baseline="middle">Fails</text>'
            + "".join(
                f'<line class="war-fail-tick war-us" x1="{x_of(e["createdOn"]):.1f}" y1="{fy:.1f}" x2="{x_of(e["createdOn"]):.1f}" y2="{fy + 10:.1f}" stroke-opacity="0.4"/>'
                for e in events if e.get("fail")
            )
        )
    curve = (f'<polyline class="war-line war-us" points="{line_pts}"/>' if relative else
             f'<polygon class="timeline-activity-area" points="{area_pts}"/>'
             f'<polyline class="timeline-activity-line" points="{line_pts}"/>')

    return (
        f'<svg viewBox="0 0 {width:.1f} {height:.1f}" width="{width:.1f}" height="{height:.1f}" '
        f'xmlns="http://www.w3.org/2000/svg">'
        + "".join(axis)
        + curve
        + "".join(player_marks)
        + "".join(milestone_els)
        + fail_row
        + "</svg>"
    )


def render_chronologie_section(battle_events, milestones, display_names, relative=False, n_wars=1):
    """Shared "Chronologie" section (heading + player filter chips + the
    activity curve) used by render_war_page (single war, real clock time,
    milestones) and render_season_page/render_index (aggregated across
    every war in scope, relative time, no milestones -- see
    aggregate_relative_battle_events). Always wrapped in #chronologie-wrap,
    even when there's nothing to plot (e.g. a season made entirely of
    legacy wars) and the div ends up empty -- index<->season navigate via
    page-transition.js's "rich" client-side transition (both have
    #chart-wrap), which only syncs a fixed list of known ids; without this
    wrapper present on every page a season with no Chronologie kept
    showing whichever page's section was live before the nav, not correct
    per-page content (page-transition.js was fixed to sync this id too, but
    that only works because the id is unconditionally here to find)."""
    if not battle_events:
        return '<div id="chronologie-wrap"></div>'
    activity_svg = render_activity_curve_svg(battle_events, milestones, relative=relative, n_wars=n_wars)

    # Selecting a chip reveals that player's timeline-player-mark lines (see
    # timeline-filter.js) over the aggregate curve, showing exactly when
    # their own tokens were played. Single-select (see timeline-filter.js).
    # Chip label/order: each player's own average "+Xh" (hours from the
    # chart's own start, same t_min the curve itself plots against -- so
    # "+Xh" on a chip lines up with where their marks actually fall on the
    # x-axis), sorted ascending -- players who typically attack early in
    # the war/relative-window show up first.
    _, t_min, _ = _timeline_domain(battle_events, milestones)
    hours_by_uid = defaultdict(list)
    for e in battle_events:
        hours_by_uid[e["uid"]].append((e["createdOn"] - t_min) / MS_PER_HOUR)
    avg_hours = {uid: sum(hs) / len(hs) for uid, hs in hours_by_uid.items()}

    chip_uids = sorted((u for u in avg_hours if not gone(u)), key=lambda u: avg_hours[u])
    player_chips = "".join(
        f'<button type="button" class="chip" data-uid="{uid}">'
        f'{html_escape(display_names.get(uid, uid))}: +{avg_hours[uid]:.0f}h</button>'
        for uid in chip_uids
    )
    legend = ""
    if relative:  # same legend line as a war page (the curve is our attacks per hour, averaged over the wars in scope)
        legend = (f'<div class="war-legend"><span class="war-legend-item"><span class="war-legend-swatch war-us"></span>'
                  f'{html_escape(OUR_GUILD_LABEL)}</span></div>')
    return (
        '<div id="chronologie-wrap"><h2>Chronologie</h2>'
        f'{legend}<div class="chips timeline-player-chips">{player_chips}</div>'
        f'<div class="timeline-scroll">{activity_svg}</div></div>'
    )


WAR_CHART_LEFT_PAD = 46
WAR_CHART_RIGHT_PAD = 24
WAR_CHART_TOP_PAD = 36  # room for the wipeout labels above the plot
WAR_CHART_H = 200
WAR_CHART_PX_PER_HOUR = 30
TOKENS_PER_PLAYER = 10  # same as ranking.TOKENS_PER_WAR


def _team_classes(our_idx, team_idx):
    return "us" if team_idx == our_idx else "them"


def _nice_step(max_val, max_ticks=6):
    """Smallest 'round' tick step (1/2/5 x 10^n) keeping <= max_ticks ticks."""
    if max_val <= 0:
        return 1
    raw = max_val / max_ticks
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def _fmt_hm(ms):
    total_min = int(round(ms / 60000))
    return f"+{total_min // 60}h{total_min % 60:02d}"


def render_score_timeline_svg(result, our_idx):
    """War-page "Chronologie": cumulative in-game score of each guild over
    real elapsed time (a point per battle), a dot on each curve where that
    guild destroyed a zone, a dashed vertical line where a guild wiped the
    other's whole battlefield (labelled with its elapsed time), and under
    the plot one row of ticks per guild marking every failed token. X is
    elapsed time from the first battle of either guild.

    Returns (svg, t_min) -- t_min so the player chips can label their own
    average "+Xh" against the very same origin."""
    events = sorted(result["battle_events"], key=lambda e: e["createdOn"])
    teams = sorted(result["guilds"], key=lambda t: (t != our_idx, t))
    t_min = events[0]["createdOn"]
    t_max = events[-1]["createdOn"]
    for z in result["zone_destroyed"]:
        t_max = max(t_max, z["createdOn"])
    for w in result["wipeouts"]:
        t_max = max(t_max, w["createdOn"])
    hours_span = max(1e-6, (t_max - t_min) / MS_PER_HOUR)

    left, right = WAR_CHART_LEFT_PAD, WAR_CHART_RIGHT_PAD
    top, chart_h = WAR_CHART_TOP_PAD, WAR_CHART_H
    chart_w = max(400.0, WAR_CHART_PX_PER_HOUR * hours_span)
    plot_right = left + chart_w
    width = plot_right + right
    baseline = top + chart_h
    height = baseline + 62

    def x_of(ts):
        return left + (ts - t_min) / (t_max - t_min) * chart_w

    # Per-team cumulative score series: [(t, running total)].
    series = {}
    fail_ts = {}
    for t in teams:
        total = 0
        pts = [(t_min, 0)]
        fails = []
        for e in events:
            if e["team"] != t:
                continue
            total += e.get("score", 0)
            pts.append((e["createdOn"], total))
            if e.get("fail"):
                fails.append(e["createdOn"])
        series[t] = pts
        fail_ts[t] = fails

    y_max_raw = max((pts[-1][1] for pts in series.values()), default=0)
    step = _nice_step(y_max_raw)
    y_max = max(step, math.ceil(y_max_raw / step) * step)

    def y_of(v):
        return baseline - (v / y_max) * chart_h

    def cum_at(t, ts):
        total = 0
        for pt_ts, pt_total in series[t]:
            if pt_ts > ts:
                break
            total = pt_total
        return total

    els = []
    v = 0
    while v <= y_max:
        y = y_of(v)
        els.append(f'<line class="timeline-axis-line" x1="{left:.1f}" y1="{y:.1f}" x2="{plot_right:.1f}" y2="{y:.1f}"/>')
        els.append(
            f'<text x="{left - 6:.1f}" y="{y + 3:.1f}" class="chart-axis-label">{int(v // 1000)}k</text>'
        )
        v += step
    h = 0
    while h * MS_PER_HOUR <= t_max - t_min:
        x = x_of(t_min + h * MS_PER_HOUR)
        els.append(f'<line class="timeline-axis-line" x1="{x:.1f}" y1="{top:.1f}" x2="{x:.1f}" y2="{baseline:.1f}"/>')
        els.append(
            f'<text x="{x:.1f}" y="{baseline + 16:.1f}" class="chart-axis-label timeline-axis-label">+{h}h</text>'
        )
        h += 6

    # Selecting a player chip reveals that player's own attack times (see
    # timeline-filter.js) -- ours only, same as before.
    for e in events:
        if e["team"] != our_idx:
            continue
        x = x_of(e["createdOn"])
        els.append(
            f'<line class="timeline-player-mark" data-uid="{e["uid"]}" x1="{x:.1f}" y1="{top:.1f}" '
            f'x2="{x:.1f}" y2="{baseline:.1f}"/>'
        )

    for t in teams:
        cls = _team_classes(our_idx, t)
        pts = " ".join(f"{x_of(ts):.1f},{y_of(v):.1f}" for ts, v in series[t])
        els.append(f'<polyline class="war-line war-{cls}" points="{pts}"/>')

    for z in sorted(result["zone_destroyed"], key=lambda z: z["createdOn"]):
        t = z["team"]
        if t not in series:
            continue
        cls = _team_classes(our_idx, t)
        cx, cy = x_of(z["createdOn"]), y_of(cum_at(t, z["createdOn"]))
        els.append(
            f'<circle class="war-dot war-{cls}" cx="{cx:.1f}" cy="{cy:.1f}" r="4">'
            f'<title>{html_escape(z["zone_type"])} détruite {_fmt_hm(z["createdOn"] - t_min)}</title></circle>'
        )

    for i, w in enumerate(sorted(result["wipeouts"], key=lambda w: w["createdOn"])):
        t = w["team"]
        if t not in series:
            continue
        cls = _team_classes(our_idx, t)
        x = x_of(w["createdOn"])
        label_y = 12 + 13 * (0 if t == our_idx else 1)
        els.append(f'<line class="war-wipeout war-{cls}" x1="{x:.1f}" y1="{label_y + 4:.1f}" x2="{x:.1f}" y2="{baseline:.1f}"/>')
        anchor = "end" if x - left > 170 else "start"
        dx = -5 if anchor == "end" else 5
        els.append(
            f'<text x="{x + dx:.1f}" y="{label_y:.1f}" class="war-wipeout-label war-{cls}" '
            f'text-anchor="{anchor}">R2 {_fmt_hm(w["createdOn"] - t_min)}</text>'
        )

    # One tick row per guild under the axis labels: a lost token each, with a
    # vertical "Fails" label at the far left, centered on the two rows.
    rows_mid_y = baseline + 24 + (len(teams) * 16 - 6) / 2
    els.append(
        f'<text x="{left - 10:.1f}" y="{rows_mid_y:.1f}" class="chart-axis-label timeline-axis-label" '
        f'transform="rotate(-90 {left - 10:.1f} {rows_mid_y:.1f})" dominant-baseline="middle">Fails</text>'
    )
    for row, t in enumerate(teams):
        cls = _team_classes(our_idx, t)
        y1 = baseline + 24 + row * 16
        for ts in fail_ts[t]:
            x = x_of(ts)
            els.append(f'<line class="war-fail-tick war-{cls}" x1="{x:.1f}" y1="{y1:.1f}" x2="{x:.1f}" y2="{y1 + 10:.1f}"/>')

    svg = (
        f'<svg viewBox="0 0 {width:.1f} {height:.1f}" width="{width:.1f}" height="{height:.1f}" '
        f'xmlns="http://www.w3.org/2000/svg">' + "".join(els) + "</svg>"
    )
    return svg, t_min


def render_tokens_chart_svg(result, our_idx):
    """"Jetons théoriquement réussis": for each guild, x = tokens used so far
    (in battle order), y = share of the guild's starting token pool
    (TOKENS_PER_PLAYER x its players) that could still have been a success --
    100% at the start, each failed token takes 1/pool off, and tokens never
    spent don't count against it."""
    events = sorted(result["battle_events"], key=lambda e: e["createdOn"])
    teams = sorted(result["guilds"], key=lambda t: (t != our_idx, t))
    pools = {
        t: TOKENS_PER_PLAYER * sum(1 for ps in result["player_stats"].values() if ps["team"] == t)
        for t in teams
    }
    curves = {}
    for t in teams:
        pool = pools[t]
        if not pool:
            continue
        fails = 0
        pts = [(0, 1.0)]
        n = 0
        for e in events:
            if e["team"] != t:
                continue
            n += 1
            if e.get("fail"):
                fails += 1
            pts.append((n, 1 - fails / pool))
        curves[t] = pts
    if not curves:
        return "", pools

    w, h = 900, 290
    left, right, top, bottom = 46, 20, 14, 30
    plot_w, plot_h = w - left - right, h - top - bottom
    x_max = max(pts[-1][0] for pts in curves.values())
    x_step = _nice_step(x_max, 6)
    x_axis_max = max(x_step, math.ceil(x_max / x_step) * x_step)
    y_min_raw = min(pt[1] for pts in curves.values() for pt in pts)
    y_min = max(0.0, math.floor(y_min_raw * 20) / 20 - 0.05)  # 5% steps, with some headroom

    def x_of(n):
        return left + n / x_axis_max * plot_w

    def y_of(v):
        return top + (1 - v) / (1 - y_min) * plot_h

    els = []
    pct = 1.0
    while pct >= y_min - 1e-9:
        y = y_of(pct)
        els.append(f'<line class="timeline-axis-line" x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}"/>')
        els.append(f'<text x="{left - 6}" y="{y + 3:.1f}" class="chart-axis-label">{round(pct * 100)}%</text>')
        pct -= 0.05 if (1 - y_min) <= 0.35 else 0.1
    n = 0
    while n <= x_axis_max:
        x = x_of(n)
        els.append(f'<line class="timeline-axis-line" x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}"/>')
        els.append(f'<text x="{x:.1f}" y="{top + plot_h + 16}" class="chart-axis-label timeline-axis-label">{int(n)}</text>')
        n += x_step
    for t in teams:
        if t not in curves:
            continue
        cls = _team_classes(our_idx, t)
        pts = " ".join(f"{x_of(nn):.1f},{y_of(v):.1f}" for nn, v in curves[t])
        els.append(f'<polyline class="war-line war-{cls}" points="{pts}"/>')
    return (
        f'<svg viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg" class="war-tokens-svg">'
        + "".join(els) + "</svg>"
    ), pools


def render_war_chronologie_section(result, our_idx, display_names):
    """"Chronologie" + "Jetons théoriquement réussis" for a war page (see
    render_score_timeline_svg / render_tokens_chart_svg). Wrapped in
    #chronologie-wrap like render_chronologie_section, which the season/index
    pages still use for their aggregate curve."""
    if not any(e["team"] == our_idx for e in result["battle_events"]):
        return '<div id="chronologie-wrap"></div>'
    svg, t_min = render_score_timeline_svg(result, our_idx)

    hours_by_uid = defaultdict(list)
    for e in result["battle_events"]:
        if e["team"] == our_idx:
            hours_by_uid[e["uid"]].append((e["createdOn"] - t_min) / MS_PER_HOUR)
    avg_hours = {uid: sum(hs) / len(hs) for uid, hs in hours_by_uid.items()}
    player_chips = "".join(
        f'<button type="button" class="chip" data-uid="{uid}">'
        f'{html_escape(display_names.get(uid, uid))}: +{avg_hours[uid]:.0f}h</button>'
        for uid in sorted((u for u in avg_hours if not gone(u)), key=lambda u: avg_hours[u])
    )
    teams = sorted(result["guilds"], key=lambda t: (t != our_idx, t))
    legend = "".join(
        f'<span class="war-legend-item"><span class="war-legend-swatch war-{_team_classes(our_idx, t)}"></span>'
        f'{html_escape(OUR_GUILD_LABEL if t == our_idx else result["guilds"][t]["name"])}</span>'
        for t in teams
    )
    tokens_svg, _ = render_tokens_chart_svg(result, our_idx)
    html = (
        '<div id="chronologie-wrap"><h2>Chronologie</h2>'
        f'<div class="war-legend">{legend}</div>'
        f'<div class="chips timeline-player-chips">{player_chips}</div>'
        f'<div class="timeline-scroll">{svg}</div>'
    )
    if tokens_svg:
        html += (
            '<h2>Jetons réussis</h2>'
            f'<div class="war-legend">{legend}</div>'
            f'<div class="war-tokens-wrap">{tokens_svg}</div>'
        )
    return html + "</div>"


ZONE_LABELS = {
    "MedicaeStation1": "MS1", "MedicaeStation2": "MS2", "HQ": "HQ", "SupplyDepot": "SD", "Armoury": "AR",
    "AntiAirBattery": "AA", "ArtilleryPosition1": "AP1", "ArtilleryPosition2": "AP2",
    "LandingPad1": "LP1", "LandingPad2": "LP2", "Bunker1": "FP1", "Bunker2": "FP2",
    "Trenches1": "FL gauche", "Trenches2": "FL milieu", "Trenches3": "FL droite",
}


ZONE_TIERS = {  # the guild battlefield level 5 (globalconfigs: guildWar levels, zoneTiers): the rarity caps of a zone's five slots
    "hero": ("Héros", ("mythic", "mythic", "legendary", "legendary", "legendary"), ("HQ", "FP1", "FP2")),
    "elite": ("Élite", ("legendary", "legendary", "epic", "epic", "epic"), ("LP1", "LP2", "AR", "SD", "MS1", "MS2")),
    "veteran": ("Vétéran", ("epic", "epic", "rare", "rare", "rare"), ("FL gauche", "FL milieu", "FL droite", "AP1", "AP2", "AA")),
}
RARITY_FR = {"mythic": ("Mythique", "Mythiques"), "legendary": ("Légendaire", "Légendaires"), "epic": ("Épique", "Épiques"), "rare": ("Rare", "Rares")}


def zone_tier_html(label):
    """The rarity badges of a zone's level (same markup as assets/zone-tier.js), "" for a label that is no zone."""
    for name, caps, labels in ZONE_TIERS.values():
        if label in labels:
            first, last = caps[0], caps[-1]
            n1 = sum(1 for c in caps if c == first)
            title = f"{name} : {n1} {RARITY_FR[first][n1 > 1]}, puis {len(caps) - n1} {RARITY_FR[last][len(caps) - n1 > 1]}"
            return f'<span class="zone-tier" title="{title}" aria-label="{title}">' + "".join(f'<i class="zt zt-{c}"></i>' for c in caps) + "</span>"
    return ""


def war_boards(maps):
    """zone type -> boardId for a war: the full table when its maps.yaml has a
    boards: block (see read_maps.py), otherwise just the 6 tracked zones,
    recovered from their map names."""
    boards = dict(maps.get("boards") or {})
    for group in ("hard", "easy"):
        for zone, name in (maps.get(group) or {}).items():
            if zone not in boards and name in MAP_BOARD_BY_NAME:
                boards[zone] = MAP_BOARD_BY_NAME[name]
    return boards


def war_layouts(maps):
    """{'ours': [zone x15], 'theirs': [zone x15]} in row-major order (3 per row),
    from the maps.yaml layout_ours / layout_theirs blocks (see read_maps.py);
    a side without a valid 15-distinct-zone layout is left out (callers fall back to
    BATTLEFIELD_ORDER)."""
    out = {}
    for key in ("ours", "theirs"):
        block = maps.get(f"layout_{key}") or {}
        rows = [block[k].split(",") for k in sorted(block, key=lambda k: int(k[1:]))]
        flat = [z.strip() for row in rows for z in row]
        if len(flat) == 15 and len(set(flat)) == 15:
            out[key] = flat
    return out


DEFENSE_VISIBLE_ROWS = 5  # rows shown per guild before the "Afficher" expand


def compute_defense_teams(result, our_idx):
    """One entry per defensive team (a player's 5 characters + machine of war,
    one of the 5 lineups each defender fields): attacks it suffered, mean score
    conceded (zone-clear bonus excluded, `adj`), share of attacks that failed,
    and the mean number of each zone buff on it per attack. Keyed per guild so
    both sides can be listed."""
    acc = {}
    for e in result["battle_events"]:
        if not e.get("defender"):
            continue
        def_team = next(t for t in result["guilds"] if t != e["team"])
        key = (def_team, e["defender"], tuple(e["units"]), e["mow"])
        a = acc.setdefault(key, {"n": 0, "score": 0, "fail": 0, "buffs": defaultdict(int), "zones": defaultdict(int), "attacks": []})
        a["attacks"].append(e)
        a["n"] += 1
        a["score"] += e["adj"]
        a["fail"] += 1 if e["fail"] else 0
        for acr, c in e.get("buffs", {}).items():
            a["buffs"][acr] += c
        a["zones"][e["zone"]] += 1
    rows = []
    for (team, uid, units, mow), a in acc.items():
        rows.append({
            "team": team, "uid": uid, "units": units, "mow": mow, "n": a["n"], "fails": a["fail"],
            "avg": a["score"] / a["n"], "fail_rate": a["fail"] / a["n"], "rar": a["attacks"][0].get("rar", "") if a["attacks"] else "",
            "buffs": {acr: c / a["n"] for acr, c in a["buffs"].items()},
            "zone": max(a["zones"], key=a["zones"].get),
            "attacks": sorted(a["attacks"], key=lambda e: e["createdOn"]),
        })
    return rows


def _unit_img(uid, prefix, mow=False):
    u = UNITS_DB.get(uid)
    cls = "unit mow" if mow else "unit"
    if not u:
        return f'<span class="{cls} unit-missing" title="{html_escape(uid)}">?</span>'
    return f'<img class="{cls}" src="{prefix}{u["image"]}" alt="{html_escape(u["name"])}" title="{html_escape(u["name"])}" loading="lazy">'


TIER_CODE = {"win": "w", "finish": "f", "fail": "x"}


def _attacks_attr(events, filterable=False):
    """data-attacks value for a clickable defense row: every attack thrown at
    that defense, as [attacker uid, outcome code, score, lineup, MoW] (read by
    defense-filter.js). filterable (Défenses page) adds what the row's figures are
    recomputed from under a filter: [..., attack archetype, failed (0 / 1), buffs]."""
    raw = json.dumps(
        [[e["uid"], TIER_CODE.get(e["tier"], "u"), round(e["adj"]), e["att_units"], e["att_mow"]]
         + ([attack_archetype_of(e["att_units"], e["att_mow"]), 1 if e["fail"] else 0, dict(e.get("buffs", {}))] if filterable else []) for e in events],
        separators=(",", ":"), ensure_ascii=False,
    )
    return html_escape(raw).replace(chr(34), "&quot;")


def _defense_modal_html(rows_events, players, prefix):
    """The shared <script id=defense-data> (names + portraits the modal needs,
    once per page) and the empty <dialog> the clicked rows fill in."""
    used_units, used_players = set(), set()
    for events in rows_events:
        for e in events:
            used_units.update(e["att_units"])
            used_units.update(e.get("units") or [])
            used_units.update(u for u in (e["att_mow"], e.get("mow")) if u)
            used_players.add(e["uid"])
            if e.get("defender"):
                used_players.add(e["defender"])
    data = {
        "units": {u: [UNITS_DB[u]["name"], prefix + UNITS_DB[u]["image"]] for u in sorted(used_units) if u in UNITS_DB},
        "players": {uid: players.get(uid, {}).get("displayName", uid) for uid in sorted(used_players)},
    }
    return (
        '<script type="application/json" id="defense-data">'
        + json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
        + "</script>"
        '<dialog id="defense-modal" class="defense-modal"><div class="dm-head"><div class="dm-title"></div>'
        '<button type="button" class="dm-close" aria-label="Fermer">×</button></div><div class="dm-body"></div></dialog>'
    )


def render_defense_table(rows, players, boards, prefix, top=None):
    """top keeps only the first `top` rows (no expand button)."""
    if not rows:
        return ""
    avgs = [r["avg"] for r in rows]
    lo, hi = min(avgs), max(avgs)
    body = []
    if top:
        rows = sorted(rows, key=lambda r: (-r["n"], r["avg"]))[:top]
    # Most tokens spent against it first (the hardest nut to crack), then the
    # lower mean score.
    for i, r in enumerate(sorted(rows, key=lambda r: (-r["n"], r["avg"]))):
        board = boards.get(r["zone"])
        m = MAPS_DB.get(board) if board else None
        zlabel = ZONE_LABELS.get(r["zone"], r["zone"])
        if m:
            zone_html = (
                f'<img class="map-thumb" src="{prefix}{m["image"]}" alt="{html_escape(m["name"])}" loading="lazy">'
                f'<span class="zone-text"><b>{zlabel}{zone_tier_html(zlabel)}</b><small>{html_escape(m["name"])}</small></span>'
            )
        else:
            zone_html = f'<span class="zone-text"><b>{zlabel}{zone_tier_html(zlabel)}</b></span>'
        comp = "".join(_unit_img(u, prefix) for u in r["units"])
        if r["mow"]:
            comp += _unit_img(r["mow"], prefix, mow=True)
        bg = value_to_bg(hi - (r["avg"] - lo), lo, hi)  # low conceded score = good = green
        hidden = "" if i < DEFENSE_VISIBLE_ROWS else " hidden"
        body.append(
            f'<tr{hidden} tabindex="0" data-rar="{r.get("rar", "")}" data-attacks="{_attacks_attr(r["attacks"])}">'
            f'<td>{html_escape(players.get(r["uid"], {}).get("displayName", r["uid"]))}</td>'
            f'<td class="zone">{zone_html}</td><td class="comp">{comp}</td>'
            f'<td>{r["n"]}</td><td{bg}>{r["avg"]:.0f}</td>'
            f'<td>{r["fail_rate"] * 100:.0f}&nbsp;%</td><td class="buffs">{_buff_list(r["buffs"])}</td></tr>'
        )
    head = (
        '<tr><th>Joueur</th><th class="zone">Zone</th><th class="comp">Composition</th>'
        '<th>Tokens</th><th>Score moy.</th><th>Échec</th><th class="buffs">Buffs</th></tr>'
    )
    table = f'<div class="table-scroll"><table class="sortable defense-table"><thead>{head}</thead><tbody>{"".join(body)}</tbody></table></div>'
    extra = len(rows) - DEFENSE_VISIBLE_ROWS
    if extra > 0:
        table += (
            f'<button type="button" class="defense-more" aria-expanded="false" aria-label="Afficher les {extra} autres" '
            f'data-extra="{extra}"><svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">'
            '<polyline points="6 9 12 15 18 9" fill="none" stroke="currentColor" stroke-width="2" '
            'stroke-linecap="round" stroke-linejoin="round"/></svg></button>'
        )
    return table


def render_defense_section(result, our_idx, boards, prefix="../", ours=True):
    """War-page "Meilleures défenses": the DEFENSE_VISIBLE_ROWS defensive teams of one guild that held best -- the attacker
    failed at least once against them -- most tokens spent against it first, with its map image, portraits (real names on
    hover) and how it held (see compute_defense_teams). ours=True: our guild's table under its own heading; ours=False: the
    opponents' tables, no heading (they sit in the "Voir l'adversaire" expand)."""
    rows = [r for r in compute_defense_teams(result, our_idx) if r["fails"] >= 1 and not (r["team"] == our_idx and gone(r["uid"]))]
    parts = []
    for team in sorted(result["guilds"], key=lambda t: (t != our_idx, t)):
        if (team == our_idx) != ours:
            continue
        table = render_defense_table([r for r in rows if r["team"] == team], result["players"], boards, prefix, top=DEFENSE_VISIBLE_ROWS)
        if table:
            parts.append(f'<div class="defense-block">{table}</div>')
    if not parts:
        return ""
    return '<div id="defense-wrap"><h2>Meilleures défenses</h2>' + "".join(parts) + "</div>" if ours else "".join(parts)


BUFF_ORDER = ["MS", "AP", "AA", "AR", "FP", "LP"]
BEST_PER_MAP = 5  # rows visible per map on the Défenses page
BEST_PER_MAP_MAX = 15  # rows kept per map; the ones past BEST_PER_MAP sit behind the chevron expand
BEST_MIN_ATTACKS = 3


def compute_defense_by_map(all_wars):
    """boardId -> list of defensive teams (across every captured war whose
    zone->board mapping is known), each with attacks suffered, mean score
    conceded (zone-clear bonus excluded), fail rate and the mean number of
    each zone buff that was on it per attack. A "team" is one defender's
    lineup on one zone in one war."""
    by_board = defaultdict(list)
    for w in all_wars:
        result = w["result"]
        boards = result.get("boards") or {}
        if not result["battle_events"] or not boards:
            continue
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        acc = {}
        for e in result["battle_events"]:
            board = boards.get(e.get("zone"))
            if not e.get("defender") or not board:
                continue
            def_team = next(t for t in result["guilds"] if t != e["team"])
            if def_team != our_idx and not _is_combined_opponent(result["guilds"][def_team]["name"]):
                continue  # same guilds as the Attaques page: ours and the combined opponents
            if def_team == our_idx and gone(e["defender"]):
                continue
            key = (board, def_team, e["defender"], tuple(e["units"]), e["mow"], e["zone"])
            a = acc.setdefault(key, {"n": 0, "score": 0, "fail": 0, "buffs": defaultdict(int), "attacks": []})
            a["attacks"].append(e)
            a["n"] += 1
            a["score"] += e["adj"]
            a["fail"] += 1 if e["fail"] else 0
            for acr, c in e.get("buffs", {}).items():
                a["buffs"][acr] += c
        for (board, team, uid, units, mow, zone), a in acc.items():
            if a["n"] < BEST_MIN_ATTACKS:
                continue
            by_board[board].append({
                "board": board, "war": w, "team": team, "uid": uid, "units": units, "mow": mow, "zone": zone,
                "n": a["n"], "avg": a["score"] / a["n"], "fail_rate": a["fail"] / a["n"], "rar": a["attacks"][0].get("rar", "") if a["attacks"] else "",
                "buffs": {acr: c / a["n"] for acr, c in a["buffs"].items()},
                "guild": OUR_GUILD_LABEL if team == our_idx else result["guilds"][team]["name"],
                "player": result["players"].get(uid, {}).get("displayName", uid),
                "attacks": sorted(a["attacks"], key=lambda e: e["createdOn"]),
                "players": result["players"],
            })
    return by_board


def _buff_list(buffs):
    """Bulleted list of the zone buffs that were on a defense: acronym x mean
    count per attack (e.g. "MS x3", "AP x1.5"), or "aucun" if there were none."""
    items = "".join(
        f'<li>{acr}&nbsp;×{buffs[acr]:.1f}</li>'.replace(".0<", "<")
        for acr in BUFF_ORDER if buffs.get(acr, 0) > 0.05
    )
    return f'<ul class="buff-list">{items}</ul>' if items else '<span class="buff-none">aucun</span>'


def _defense_filters(boards, guild_boards, prefix):
    """The two filter lines of a guild of the Défenses page: its maps (in the order of the blocks below), then the archetypes of the attacks thrown at its listed defenses."""
    def chip(cls, f, v, label, pressed):
        return f'<button type="button" class="{cls}" data-df="{f}" data-v="{v}" aria-pressed="{"true" if pressed else "false"}">{label}</button>'

    maps = chip("map-chip sim-map-chip atk-map-all", "map", "", "<span>Toutes</span>", True)
    for i, board in enumerate(boards):
        m, n = MAPS_DB[board], len(guild_boards[board])
        maps += chip("map-chip sim-map-chip", "map", i, f'<span class="sim-map-art"><img class="map-chip-img" src="{prefix}{m["image"]}" alt="" loading="lazy"></span>'
                     f'<span>{html_escape(m["name"])}</span><small>{n} déf.</small>', False)
    played = {attack_archetype_of(e["att_units"], e["att_mow"]) for board in boards for r in guild_boards[board] for e in r["attacks"]}
    archs = chip("lvl-chip", "arch", "", "Toutes les attaques", True)
    for i, (name, unit, _) in enumerate(ATTACK_ARCHETYPES):
        if i not in played:
            continue
        icon = UNITS_DB.get(unit)
        img = f'<img class="arch-ico" src="{prefix}{icon["image"]}" alt="" loading="lazy">' if icon else ""
        archs += chip("lvl-chip arch-chip", "arch", i, img + html_escape(name), False)
    return (f'<div class="attacks-plain def-filters"><div class="sim-maps" role="group" aria-label="Filtrer par map">{maps}</div>'
            f'<div class="lvl-filter" role="group" aria-label="Archétype de l\'attaque">{archs}</div></div>')


def render_defense_by_map(all_wars, prefix=""):
    """The Défenses page: one section per defending guild, ours first then the combined opponents (anchors at the side jump to them, like on the Attaques page). In each, for every
    map (board), the guild's best defensive teams seen across all captured wars -- lowest mean score conceded first -- with the zone buffs each one had on it. Every map is a
    <details>; the one with the most data opens by default. A row opens every attack thrown at that defense during its war. Under the title, two filter lines (same look as the\n    Attaques page's, applied by defense-filter.js): the map, then the archetype of the attack; the rows' figures and their dialog are then those of these attacks only."""
    by_board = compute_defense_by_map(all_wars)
    if not by_board:
        return '<div id="defense-map-wrap"></div>', [], {}
    by_guild = defaultdict(lambda: defaultdict(list))
    for board, rows in by_board.items():
        for r in rows:
            by_guild[r["guild"]][board].append(r)
    foes = sorted((g for g in by_guild if g != OUR_GUILD_LABEL), key=lambda g: (guild_number(g) or 99, g))
    ordered = ([OUR_GUILD_LABEL] if OUR_GUILD_LABEL in by_guild else []) + foes
    shown_attacks, all_players = [], {}
    navs, sections = [], []
    for guild in ordered:
        guild_boards = by_guild[guild]
        blocks = []
        order = sorted((b for b in guild_boards if b in MAPS_DB), key=lambda b: -len(guild_boards[b]))
        for i, board in enumerate(order):
            m = MAPS_DB[board]
            rows = sorted(guild_boards[board], key=lambda r: (r["avg"], -r["n"]))  # all of them: the filters pick among all, BEST_PER_MAP_MAX are listed at most
            for r in rows:
                shown_attacks.append(r["attacks"])
                all_players.update(r["players"])
            diff = {"hard": "+2", "easy": "+0,5"}.get(m.get("difficulty"), "")
            badge = f'<span class="map-bonus">{diff}&nbsp;pts</span>' if diff else ""
            trs = []
            for ri, r in enumerate(rows):
                comp = "".join(_unit_img(u, prefix) for u in r["units"])
                if r["mow"]:
                    comp += _unit_img(r["mow"], prefix, mow=True)
                wr = r["war"]
                label = f'S{wr["season"]}&nbsp;G{wr["war_number"]}' if wr.get("war_number") else f'S{wr["season"]}'
                trs.append(
                    f'<tr{" hidden" if ri >= BEST_PER_MAP else ""} tabindex="0" data-rar="{r.get("rar", "")}" data-attacks="{_attacks_attr(r["attacks"], filterable=True)}" data-map="{prefix}{m["image"]}" data-map-name="{html_escape(m["name"])}" '
                    f'data-zone="{html_escape(ZONE_LABELS.get(r["zone"], r["zone"]))}" data-war="{html_escape(r["guild"])} · {label}"><td>{html_escape(r["player"])}</td>'
                    f'<td class="guild">{html_escape(r["guild"])}<small>{label} · {ZONE_LABELS.get(r["zone"], r["zone"])}{zone_tier_html(ZONE_LABELS.get(r["zone"], r["zone"]))}</small></td>'
                    f'<td class="comp">{comp}</td><td>{r["n"]}</td><td>{r["avg"]:.0f}</td>'
                    f'<td>{r["fail_rate"] * 100:.0f}&nbsp;%</td><td class="buffs">{_buff_list(r["buffs"])}</td></tr>'
                )
            head = (
                '<tr><th>Joueur</th><th class="guild">Guilde</th><th class="comp">Composition</th>'
                '<th>Tokens</th><th>Score moy.</th><th>Échec</th><th class="buffs">Buffs</th></tr>'
            )
            extra = min(len(rows), BEST_PER_MAP_MAX) - BEST_PER_MAP
            more = (
                f'<button type="button" class="defense-more" aria-expanded="false" aria-label="Afficher les {extra} autres" '
                f'data-extra="{extra}"><svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">'
                '<polyline points="6 9 12 15 18 9" fill="none" stroke="currentColor" stroke-width="2" '
                'stroke-linecap="round" stroke-linejoin="round"/></svg></button>'
            ) if extra > 0 else ""
            blocks.append(
                f'<details class="map-defense defense-block" data-board="{i}" data-max="{BEST_PER_MAP_MAX}"{" open" if i == 0 else ""}><summary>'
                f'<img class="map-thumb" src="{prefix}{m["image"]}" alt="" loading="lazy">'
                f'<span class="map-name">{html_escape(m["name"])}</span>{badge}'
                f'<span class="map-count">{len(guild_boards[board])} défense{"s" if len(guild_boards[board]) > 1 else ""}</span></summary>'
                f'<div class="table-scroll"><table class="defense-table"><thead>{head}</thead><tbody>{"".join(trs)}</tbody></table></div>'
                + more + "</details>"
            )
        ours = guild == OUR_GUILD_LABEL
        slug = "opp-us" if ours else f"opp-{foes.index(guild)}-" + re.sub(r"[^a-z0-9]+", "-", guild.lower()).strip("-")
        mark = '<span class="oc-mark"></span>' if ours else guild_badge(guild, prefix)
        title = "Nos défenses" if ours else f"Défenses de {guild}"
        navs.append(f'<a class="map-chip ns-chip opp-chip" data-boss="{slug}" href="#{slug}" title="{html_escape(title if ours else guild)}">{mark}'
                    f'<span class="oc-name">{html_escape(guild)}</span></a>')
        sections.append(f'<section class="ns-boss opp-section" id="{slug}" data-boss="{slug}"><h2 class="opp-title">{mark}{html_escape(title)}</h2>'
                        + _defense_filters(order, guild_boards, prefix) + "".join(blocks) + '<p class="def-empty" hidden>Aucune défense avec ces filtres</p></section>')
    nav = '<nav class="map-filter ns-filter opp-nav" aria-label="Aller à une guilde">' + "".join(navs) + "</nav>"
    return (
        f'<div id="defense-map-wrap"><div class="ns-view" data-view="cur">{nav}{"".join(sections)}</div>'
        f'<script src="{prefix}assets/saison-prochaine.js?v={ASSETS_VERSION}"></script></div>'
    ), shown_attacks, all_players


BATTLEFIELD_ORDER = [
    "MedicaeStation1", "HQ", "MedicaeStation2", "SupplyDepot", "LandingPad2", "Armoury",
    "ArtilleryPosition1", "AntiAirBattery", "ArtilleryPosition2", "Bunker1", "LandingPad1", "Bunker2",
    "Trenches1", "Trenches2", "Trenches3",
]  # the in-game map grid, row by row (3 per row)


def compute_battlefield(result):
    """team -> zone -> defenders (usually 2 per zone), each with the lineups
    it fielded (numbered in the order the attackers first reached them, i.e.
    line 1..5) and every attack thrown at it."""
    by = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for e in result["battle_events"]:
        if not e.get("defender"):
            continue
        def_team = next(t for t in result["guilds"] if t != e["team"])
        by[def_team][e["zone"]][e["defender"]].append(e)
    out = {}
    for team, zones in by.items():
        out[team] = {}
        for zone, defenders in zones.items():
            entries = []
            for uid, events in defenders.items():
                events = sorted(events, key=lambda e: e["createdOn"])
                lines, order = {}, []
                for e in events:
                    k = (tuple(e["units"]), e["mow"])
                    if k not in lines:
                        lines[k] = {"units": e["units"], "mow": e["mow"], "n": 0, "fails": 0, "score": 0, "rar": e.get("rar", "")}
                        order.append(k)
                    ln = lines[k]
                    ln["n"] += 1
                    ln["fails"] += 1 if e["fail"] else 0
                    ln["score"] += e["adj"]
                    e["_line"] = order.index(k)
                # the in-game order: the lines of the higher rarity first (the 2 first lines of a zone are one tier above the 3 others), then the order the attackers reached them
                rank = {"m": 0, "l": 1, "e": 2, "r": 3}
                final = sorted(range(len(order)), key=lambda i: (rank.get(lines[order[i]]["rar"], 4), i))
                for e in events:
                    e["_line"] = final.index(e["_line"]) + 1
                entries.append({"uid": uid, "events": events, "lines": [lines[order[i]] for i in final]})
            out[team][zone] = sorted(entries, key=lambda d: -len(d["events"]))
    return out


def _battlefield_chip(entry, zone, board_name, board_img, players, atk_name=""):
    """One defender button under a map tile; its data-def feeds the modal
    (lineups on top, every attack below)."""
    name = players.get(entry["uid"], {}).get("displayName", entry["uid"])
    payload = {
        "p": entry["uid"], "z": ZONE_LABELS.get(zone, zone), "m": board_name, "i": board_img,
        "l": [[ln["units"], ln["mow"], ln["n"], ln["fails"], round(ln["score"] / ln["n"]), ln["rar"]] for ln in entry["lines"]],
        "a": [[e["uid"], TIER_CODE.get(e["tier"], "u"), round(e["adj"]), e["att_units"], e["att_mow"],
               e["_line"]] for e in entry["events"]],
    }
    attr = html_escape(json.dumps(payload, separators=(",", ":"), ensure_ascii=False)).replace(chr(34), "&quot;")
    fails = sum(1 for e in entry["events"] if e["fail"])
    return (
        f'<button type="button" class="map-def" data-def="{attr}">'
        f'<span class="map-def-name">VS {html_escape(name)}</span>'
        f'<small>{html_escape(atk_name)} · {ZONE_LABELS.get(zone, zone)}</small>'
        f'<small>{len(entry["events"])} att. · {fails} échec{"s" if fails > 1 else ""}</small></button>'
    )


def render_battlefield_section(result, our_idx, boards, prefix="../", attack_tables=None, attacks_script=""):
    """Bottom of a war page: the full map, one 3x5 grid of tiles per guild, in two sections (the opponent's first, then ours) that the anchors at the side jump to, like the
    boss anchors of the Saisons page. Each tile is the zone's map with its defenders underneath; clicking a defender opens the modal. Under each grid sits the table of the
    attacks that landed on it (attack_tables, keyed by the ATTACKING team)."""
    field = compute_battlefield(result)
    if not field:
        return ""
    teams = [t for t in sorted(result["guilds"]) if t != our_idx] + [our_idx]  # the attackers: the opponent first (what it did to us), then us (what we did to it)
    sections, navs = [], []
    for atk_team in teams:
        team = next((t for t in result["guilds"] if t != atk_team), None)  # the defending guild: the one whose maps are shown
        atk_name = OUR_GUILD_LABEL if atk_team == our_idx else result["guilds"][atk_team]["name"]
        tiles = []
        # this war's real layout for the defending guild if known (row 1 at the bottom), else the default order
        order = (result.get("layouts") or {}).get("ours" if team == our_idx else "theirs")
        if order:
            # the save lists the rows from the player's own line (row 1) outwards: row 1 is at the BOTTOM of the map
            order = [z for r in range(4, -1, -1) for z in order[r * 3: r * 3 + 3]]
        else:
            order = BATTLEFIELD_ORDER
        for zone in order:
            m = MAPS_DB.get(boards.get(zone)) if boards.get(zone) else None
            img = f'<img src="{prefix}{m["image"]}" alt="{html_escape(m["name"])}" loading="lazy">' if m else '<div class="map-tile-noimg"></div>'
            chips = "".join(
                _battlefield_chip(d, zone, m["name"] if m else "", (prefix + m["image"]) if m else "", result["players"], atk_name)
                for d in field.get(team, {}).get(zone, [])
            )
            tiles.append(
                f'<div class="map-tile"><div class="map-tile-head"><b>{ZONE_LABELS.get(zone, zone)}</b>'
                f'<span>{html_escape(m["name"]) if m else ""}</span></div>{img}'
                f'<div class="map-tile-defs">{chips}</div></div>'
            )
        under = (attack_tables or {}).get(atk_team, "")
        slug = "side-us" if atk_team == our_idx else "side-them"
        mark = '<span class="oc-mark"></span>' if atk_team == our_idx else (guild_badge(atk_name, prefix) or '<span class="oc-mark oc-them"></span>')
        title = "Nos attaques" if atk_team == our_idx else f"Attaques de {atk_name}"
        navs.append(f'<a class="map-chip ns-chip opp-chip" data-boss="{slug}" href="#{slug}" title="{html_escape(title)}">{mark}<span class="oc-name">{html_escape(atk_name)}</span></a>')
        sections.append(
            f'<section class="ns-boss opp-section" id="{slug}" data-boss="{slug}"><h2 class="opp-title">{mark}{html_escape(title)}</h2>'
            f'<div class="battlefield opp-one opp-war"><div class="battlefield-side side-0"><div class="battlefield-grid">{"".join(tiles)}</div>{under}</div></div></section>'
        )
    nav = '<nav class="map-filter ns-filter opp-nav" aria-label="Aller à une guilde">' + "".join(navs) + "</nav>"
    return ('<div id="battlefield-wrap"><div class="ns-view" data-view="cur">' + nav + "".join(sections) + "</div>" + attacks_script
            + f'<script src="{prefix}assets/saison-prochaine.js?v={ASSETS_VERSION}"></script></div>')


COMBINED_OPPONENTS = {"Bloody Rose", "Ti'lath's Changers", "Red Corsairs"}  # + any guild with "Alpha Legion" in its name


GUILD_NUMBERS = {"Bloody Rose": 1, "Ti'lath's Changers": 2, "Alpha Legion": 3, "Red Corsairs": 4}  # the opponents we compare ourselves to


def guild_number(name):
    for guild, n in GUILD_NUMBERS.items():
        if guild in name:
            return n
    return None


def guild_badge(name, prefix=""):
    """The player insignias' laurel frame around the guild's number (1 orange, 2 teal, 3 gold, 4 silver)."""
    n = guild_number(name)
    if not n:
        return ""
    tier = rosters_mod.badge_tier(n)
    return (f'<span class="ins-frame guild-badge tier-{tier}"><span class="ins-core"><b>{rosters_mod.rank_label(n, prefix)}</b></span>'
            f'<img class="ins-frame-img" src="{prefix}assets/ui/avatar_frame_war.png" alt=""></span>')


def _is_combined_opponent(name):
    return name in COMBINED_OPPONENTS or "Alpha Legion" in name


def _attacks_filters(rows, atk, prefix, replay=True):
    """The filter lines of a section of the Attaques page, applied by attacks-table.js: the map (chips like the Simulation page's), "with a replay" (like the Metas page; not for
    the opponents, who have none) and the outcome (win / finish / fail). rows are the attack rows of that section (see render_opponent_map), atk the lookup tables they index."""
    def chip(cls, f, v, label, pressed):
        return f'<button type="button" class="{cls}" data-f="{f}" data-v="{html_escape(v)}" aria-pressed="{"true" if pressed else "false"}">{label}</button>'

    outcomes = "".join(chip("lvl-chip", "res", v, label, not v) for v, label in (("", "Toutes"), ("w", "Wins"), ("f", "Finishes"), ("x", "Fails")))
    archs = chip("lvl-chip", "arch", "", "Toutes les défenses", True)
    for i, (name, _) in enumerate(SIM_ARCHETYPES):
        icon = UNITS_DB.get(ARCHETYPE_ICONS.get(name))
        img = f'<img class="arch-ico" src="{prefix}{icon["image"]}" alt="" loading="lazy">' if icon else ""
        archs += chip("lvl-chip arch-chip", "arch", str(i), img + html_escape(name), False)
    boards = list(atk["m"])
    count = Counter(r[8] for r in rows if r[8] >= 0)
    maps = chip("map-chip sim-map-chip atk-map-all", "map", "", "<span>Toutes</span>", True)
    for i, n in count.most_common():
        m = MAPS_DB[boards[i]]
        maps += chip("map-chip sim-map-chip", "map", str(i), f'<span class="sim-map-art"><img class="map-chip-img" src="{prefix}{m["image"]}" alt="" loading="lazy"></span>'
                     f'<span>{html_escape(m["name"])}</span><small>{n} att.</small>', False)
    rep = chip("lvl-chip rep-toggle", "rep", "", '<span class="atk-playmark" aria-hidden="true">▶</span> Replays uniquement '
               f'<small>({sum(1 for r in rows if r[11])})</small>', False)
    return (f'<div class="sim-maps" role="group" aria-label="Filtrer par map">{maps}</div>'
            + (f'<div class="lvl-filter rep-filter">{rep}</div>' if replay else "")
            + f'<div class="lvl-filter" role="group" aria-label="Résultat">{outcomes}</div>'
            + f'<div class="lvl-filter" role="group" aria-label="Archétype de la défense">{archs}</div>')


def render_opponent_map(all_wars, prefix=""):
    """The Attaques page (was "Stratégie"): one section per guild, ours first then the COMBINED_OPPONENTS (anchors at the side jump to them, like the boss anchors of the Saisons
    page). Each section has the same shape: the filter lines (see _attacks_filters), one pill per attacking player and the attacks of the player chosen, latest first. Ours are
    all our attacks, whoever the opponent; an opponent's are its attacks on our defences. Returns (html, events for the modal, players for the modal)."""
    events_all, players_all = [], {}
    atk = {"u": {}, "p": {}, "z": {}, "m": {}}  # lookup tables of the attacks data blob (value -> index)
    OURS = ""  # the key of our own section among the guild names
    rows = defaultdict(list)  # guild -> [(time, attack row)]
    attackers = defaultdict(dict)  # guild -> {uid: name}

    def aidx(table, key):
        if key not in atk[table]:
            atk[table][key] = len(atk[table])
        return atk[table][key]

    replays = load_replay_index()

    for w in all_wars:
        result = w["result"]
        boards = result.get("boards") or {}
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        opp_idx = next((t for t in result["guilds"] if t != our_idx), None)
        if our_idx is None:
            continue
        war_tag = f'S{w["season"]} G{w["war_number"]}' if w.get("war_number") else f'S{w["season"]}'
        opp_name = result["guilds"][opp_idx]["name"] if opp_idx is not None else None
        for e in result["battle_events"]:
            ours = e["team"] == our_idx
            if not e.get("defender") or not e.get("att_units"):
                continue
            if (ours and gone(e["uid"])) or (not ours and not (opp_name and _is_combined_opponent(opp_name))):
                continue
            guild = OURS if ours else opp_name
            board = boards.get(e["zone"])
            events_all.append([e])
            players_all.update(result["players"])
            attackers[guild][e["uid"]] = result["players"].get(e["uid"], {}).get("displayName", e["uid"])
            rows[guild].append((e["createdOn"], [
                aidx("p", e["uid"]), TIER_CODE.get(e["tier"], "u"), round(e["adj"]),
                [aidx("u", u) for u in e["att_units"]], aidx("u", e["att_mow"]) if e["att_mow"] else -1,
                [aidx("u", u) for u in e["units"]], aidx("u", e["mow"]) if e["mow"] else -1,
                aidx("z", f'{ZONE_LABELS.get(e["zone"], e["zone"])} · {war_tag}'),
                aidx("m", board) if board in MAPS_DB else -1, -1, e.get("rar", ""),
                replays.get(f'{e["uid"]}|{e["createdOn"]}', "") if ours else "",
                archetype_of(e["units"], e["mow"]),
            ]))

    if not rows:
        return '<div id="opp-map-wrap"></div>', [], {}

    foes = sorted((g for g in rows if g != OURS), key=lambda g: (guild_number(g) or 99, g))
    ordered = ([OURS] if OURS in rows else []) + foes
    our_mark = '<span class="oc-mark"></span>'
    navs, sections, teams = [], [], []
    for i, g in enumerate(ordered):
        ours = g == OURS
        slug = "opp-us" if ours else f"opp-{foes.index(g)}-" + re.sub(r"[^a-z0-9]+", "-", g.lower()).strip("-")
        mark = our_mark if ours else guild_badge(g, prefix)
        title = "Nos attaques" if ours else f"Attaques de {g}"
        team_rows = [row for _, row in sorted(rows[g], key=lambda r: -r[0])]
        teams.append(team_rows)
        pills = '<button type="button" class="chip active" data-p="all">Tous les joueurs</button>' + "".join(
            f'<button type="button" class="chip" data-p="{atk["p"][uid]}">{html_escape(name)}</button>'
            for uid, name in sorted(attackers[g].items(), key=lambda kv: kv[1].lower())
        )
        navs.append(f'<a class="map-chip ns-chip opp-chip" data-boss="{slug}" href="#{slug}" title="{html_escape(title if ours else g)}">{mark}'
                    f'<span class="oc-name">{html_escape(OUR_GUILD_LABEL if ours else g)}</span></a>')
        sections.append(
            f'<section class="ns-boss opp-section" id="{slug}" data-boss="{slug}"><h2 class="opp-title">{mark}{html_escape(title)}</h2>'
            f'<div class="attacks-block attacks-plain" data-team="{i}">{_attacks_filters(team_rows, atk, prefix, replay=ours)}'
            f'<div class="chips attacks-chips timeline-player-chips">{pills}</div>'
            '<div class="attacks-scroll"><table class="attacks-table"><thead><tr><th class="a-comp">Attaque</th><th class="a-def">Contre</th>'
            '<th class="a-score">Score</th><th class="a-map">Map</th></tr></thead><tbody></tbody></table></div></div></section>'
        )
    nav = '<nav class="map-filter ns-filter opp-nav" aria-label="Aller à une guilde">' + "".join(navs) + "</nav>"
    data = {
        "u": list(atk["u"]), "p": list(atk["p"]), "z": list(atk["z"]),
        "m": [[MAPS_DB[b]["name"], prefix + MAPS_DB[b]["image"]] for b in atk["m"]],
        "t": teams, "r": prefix,
    }
    script = ('<script type="application/json" id="attacks-data">'
              + json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/") + "</script>")
    html = (f'<div id="opp-map-wrap"><div class="ns-view" data-view="cur">{nav}{"".join(sections)}</div>{script}'
            f'<script src="{prefix}assets/saison-prochaine.js?v={ASSETS_VERSION}"></script></div>')
    return html, events_all, players_all


def build_attacks(result, our_idx, boards, prefix="../"):
    """Per-guild attack tables for the bottom of a war page. Returns
    ({attacking team: table html}, data <script> html): the tables are placed
    under the map where those attacks landed (see render_battlefield_section) --
    their attacks under our defense map, ours under theirs. One pill per attacking
    player; exactly one player is shown at a time (the first pill is preselected).
    Rows are built client-side (attacks-table.js) from a compact JSON blob that
    indexes into its own unit/player/map lists; names and portraits come from the
    page's shared #defense-data blob."""
    compute_battlefield(result)  # numbers each attack's defense line (e["_line"])
    events = sorted((e for e in result["battle_events"] if e.get("defender")), key=lambda e: e["createdOn"])
    if not events:
        return {}, ""
    units, players, zones, maps = {}, {}, {}, {}

    def idx(table, key):
        if key not in table:
            table[key] = len(table)
        return table[key]

    teams = sorted(result["guilds"], key=lambda t: (t != our_idx, t))
    replays = load_replay_index()  # "player|time of the attack" -> replay id (scripts/replays.py matches the game's guild war replays to the attacks of the capture)
    tables, rows_by_team = {}, []
    for ti, team in enumerate(teams):
        rows, attackers = [], {}
        for e in events:
            if e["team"] != team:
                continue
            board = boards.get(e["zone"])
            m = MAPS_DB.get(board) if board else None
            mi = idx(maps, board) if m else -1
            pi = idx(players, e["uid"])
            if not (team == our_idx and gone(e["uid"])):
                attackers[e["uid"]] = pi
            rows.append([
                pi, TIER_CODE.get(e["tier"], "u"), round(e["adj"]),
                [idx(units, u) for u in e["att_units"]], idx(units, e["att_mow"]) if e["att_mow"] else -1,
                [idx(units, u) for u in e["units"]], idx(units, e["mow"]) if e["mow"] else -1,
                idx(zones, ZONE_LABELS.get(e["zone"], e["zone"])), mi, -1, e.get("rar", ""), replays.get(f'{e["uid"]}|{e["createdOn"]}', ""),
            ])
        rows_by_team.append(rows)
        if not rows:
            continue
        pills = "".join(
            f'<button type="button" class="chip{" active" if n == 0 else ""}" data-p="{pi}">'
            f'{html_escape(result["players"].get(uid, {}).get("displayName", uid))}</button>'
            for n, (uid, pi) in enumerate(sorted(
                attackers.items(), key=lambda kv: result["players"].get(kv[0], {}).get("displayName", kv[0]).lower()
            ))
        )
        tables[team] = (
            f'<div class="attacks-block" data-team="{ti}"><div class="chips attacks-chips timeline-player-chips">{pills}</div>'
            '<div class="attacks-scroll"><table class="attacks-table"><thead><tr>'
            '<th class="a-comp">Attaque</th><th class="a-def">Contre</th>'
            '<th class="a-score">Score</th><th class="a-map">Map</th>'
            '</tr></thead><tbody></tbody></table></div></div>'
        )
    data = {
        "u": list(units), "p": list(players), "z": list(zones),
        "m": [[MAPS_DB[b]["name"], prefix + MAPS_DB[b]["image"]] for b in maps],
        "t": rows_by_team, "r": prefix,
    }
    script = (
        '<script type="application/json" id="attacks-data">'
        + json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\\\/")
        + "</script>"
    )
    return tables, script


FR_MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def _fmt_int(n):
    return f"{int(round(n)):,}".replace(",", " ")


def _fmt_pct(x):
    return f"{x * 100:.1f}".replace(".", ",") + " %"


def _fmt_day(ts_ms):
    d = datetime.datetime.fromtimestamp(ts_ms / 1000)
    return f"{d.day} {FR_MONTHS[d.month - 1]}"


def compute_war_recap(result, our_idx):
    """Per-guild totals for the war-page recap card: score (sum of raw battle
    scores, the same series the Chronologie curve plots), attacks used,
    successful attacks (win/finish), dropped tokens (fails), unused tokens
    (pool minus attacks used -- abandoned battles are refunded so they don't
    count as used) and abandoned battles."""
    out = {}
    for t in result["guilds"]:
        stats = [ps for ps in result["player_stats"].values() if ps["team"] == t]
        played = sum(ps["played"] for ps in stats)
        cleared = sum(ps["win"] + ps["finish"] for ps in stats)
        dropped = sum(ps["fail"] for ps in stats)
        pool = TOKENS_PER_PLAYER * len(stats)
        evs = [e for e in result["battle_events"] if e["team"] == t]
        score = sum(e.get("score", 0) for e in evs)
        # Points per token excludes the zone-clear bonus (`adj`, see
        # ranking.py): only what the played tokens themselves earned.
        token_score = sum(e.get("adj", 0) for e in evs)
        out[t] = {
            "name": OUR_GUILD_LABEL if t == our_idx else result["guilds"][t]["name"],
            "score": score, "played": played, "cleared": cleared, "dropped": dropped,
            "remaining": max(0, pool - played),
            "abandoned": result.get("abandoned", {}).get(t, 0),
            "rate": cleared / played if played else 0.0,
            "ppt": token_score / played if played else 0.0,
        }
    return out


def render_war_recap(result, our_idx, outcome, season, war_number):
    """Recap card shown at the top of a war page (replaces the old
    Victoire/Défaite pill for wars with a full capture): header with war
    number and dates, both guilds' total score with a share bar, then a
    head-to-head table of rates/counts (our side amber, theirs red),
    and the result pill."""
    recap = compute_war_recap(result, our_idx)
    them_idx = next(t for t in result["guilds"] if t != our_idx)
    us, them = recap[our_idx], recap[them_idx]

    evs = result["battle_events"]
    first, last = min(e["createdOn"] for e in evs), max(e["createdOn"] for e in evs)
    d1, d2 = _fmt_day(first), _fmt_day(last)
    dates = d1 if d1 == d2 else f"{d1} – {d2}"
    title = f"Guerre {war_number}" if war_number else "Guerre"
    if season:
        title = f"Saison {season} · {title}"

    total = us["score"] + them["score"]
    share_us = us["score"] / total if total else 0.5

    def row(label, a, b, fmt, scale):
        # Fixed per-row scale (value == scale fills the bar); anything above
        # it is capped at a full bar.
        wa = min(a / scale, 1) * 100
        wb = min(b / scale, 1) * 100
        return (
            '<div class="rc-row">'
            f'<div class="rc-bar-wrap rc-left"><span class="rc-bar war-us" style="width:{wa:.1f}%"></span></div>'
            f'<span class="rc-val war-us">{fmt(a)}</span>'
            f'<span class="rc-label">{label}</span>'
            f'<span class="rc-val war-them">{fmt(b)}</span>'
            f'<div class="rc-bar-wrap rc-right"><span class="rc-bar war-them" style="width:{wb:.1f}%"></span></div>'
            '</div>'
        )

    rows = "".join([
        row("Taux de réussite", us["rate"], them["rate"], _fmt_pct, 1.0),
        row("Points par jeton", us["ppt"], them["ppt"], _fmt_int, 1600),
        row("Attaques réussies", us["cleared"], them["cleared"], _fmt_int, 300),
        row("Jetons restants", us["remaining"], them["remaining"], _fmt_int, 10),
        row("Jetons perdus", us["dropped"], them["dropped"], _fmt_int, 60),
        row("Abandons", us["abandoned"], them["abandoned"], _fmt_int, 3),
    ])

    banner = ""
    if outcome in ("win", "loss"):
        text = "Victoire" if outcome == "win" else "Défaite"
        banner = f'<p class="rc-banner {"is-win" if outcome == "win" else "is-loss"}">{text}</p>'

    return (
        '<section class="war-recap">'
        f'<header class="rc-head"><span class="rc-title">{html_escape(title)}</span>'
        f'<span class="rc-dates">{html_escape(dates)}</span></header>'
        '<div class="rc-body">'
        '<div class="rc-teams">'
        f'<div class="rc-team"><span class="rc-name"><i class="rc-dot war-us"></i>{html_escape(us["name"])}</span>'
        f'<span class="rc-score">{_fmt_int(us["score"])}</span></div>'
        '<span class="rc-vs">vs</span>'
        f'<div class="rc-team rc-team-right"><span class="rc-name">{html_escape(them["name"])}<i class="rc-dot war-them"></i></span>'
        f'<span class="rc-score">{_fmt_int(them["score"])}</span></div>'
        '</div>'
        f'<div class="rc-share"><span class="war-us" style="width:{share_us * 100:.1f}%"></span>'
        f'<span class="war-them" style="width:{(1 - share_us) * 100:.1f}%"></span></div>'
        f'<div class="rc-share-labels"><span>{round(share_us * 100)} % des points</span>'
        f'<span>{round((1 - share_us) * 100)} %</span></div>'
        f'<div class="rc-rows">{rows}</div>'
        f'{banner}'
        '</div></section>'
    )


def render_war_page(slug, result, season, outcome=None, active_uids=frozenset(), war_number=None):
    guilds = result["guilds"]
    hard_cols = result["hard_cols"]
    easy_cols = result["easy_cols"]

    our_idx = find_team_idx(guilds, OUR_GUILD)
    our_rows = [r for r in guild_rows(result, our_idx) if not gone(r[2])]
    # War end date next to the result badge -- only for wars with real log
    # timestamps (legacy wars have none, see legacy_ranking.py, where
    # war_end is just a placeholder 0, not an actual date).
    date_str = None
    if result["battle_events"]:
        date_str = datetime.datetime.fromtimestamp(result["war_end"] / 1000).strftime("%d/%m/%Y")
    if any(e["team"] == our_idx for e in result["battle_events"]):
        body = render_war_recap(result, our_idx, outcome, season, war_number)
    else:
        body = render_result_badge(outcome, date_str)

    # Chronologie + Jetons théoriquement réussis -- only possible for wars
    # with raw per-battle data (legacy wars have none, see legacy_ranking.py,
    # and a hand-supplemented war drops its battle_events, see ranking.py),
    # so the section is simply left empty for those.
    display_names = {uid: p.get("displayName", uid) for uid, p in result["players"].items()}
    has_strategy = any(e.get("defender") for e in result["battle_events"])
    body += "<h2>Détail</h2>" + render_table(our_rows, hard_cols, easy_cols, attacks=has_strategy)
    body += render_war_chronologie_section(result, our_idx, display_names)
    one = [{"result": result, "slug": slug}]
    names, averages, win_rate, tokens, buffs, maps_ = compute_wars_averages(one)
    if averages:
        body += "<h2>Scores</h2>" + render_average_chart(names, averages, win_rate, tokens, buffs, maps_, *compute_score_distributions(one), active_uids,
                                                         scope="war", medicae=compute_medicae_reliability(one), win_only=compute_win_only_rate(one), fights=compute_fight_counts(one))

    other_tables = []
    for team_idx in sorted(guilds):
        if team_idx == our_idx:
            continue
        rows = guild_rows(result, team_idx)
        other_tables.append(render_table(rows, hard_cols, easy_cols, attacks=has_strategy))

    body += render_defense_section(result, our_idx, result.get("boards") or {})
    # the opponent's table and best defences stay folded away, at the bottom
    their_defense = render_defense_section(result, our_idx, result.get("boards") or {}, ours=False)
    if other_tables or their_defense:
        body += ('<details class="adv-expand"><summary>Voir l\'adversaire</summary>'
                 + ("<h2>Adversaires</h2>" + "".join(other_tables) if other_tables else "")
                 + (f'<div class="adv-defense"><h2>Meilleures défenses</h2>{their_defense}</div>' if their_defense else "")
                 + "</details>")
    if has_strategy:
        # the Défense rows and the Détail cells open the shared modal; it needs its names/portraits blob, the Détail cells also the attacks (same data as the Stratégie page)
        body += build_attacks(result, our_idx, result.get("boards") or {})[1] + _defense_modal_html([[e for e in result["battle_events"] if e.get("defender")]], result["players"], "../")
    header_action = strategy_button(slug + "-strategie.html") if has_strategy else ""

    title = ", ".join(opponent_names(result, our_idx)) or slug
    back_link = back_link_html(f"../seasons/{season}.html", f"Saison {season}")
    html = render_page(nav_sub=f"war-{season}", nav_wars=(season, slug), title=title, asset_prefix="../", body=body, back_link=back_link, title_class="", header_extra="", header_action=header_action, v=ASSETS_VERSION)
    out_path = os.path.join(DOCS_DIR, "wars", slug + ".html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def render_war_strategy_page(slug, result, season):
    """""Attaques" page of a war (was "Stratégie") (button next to the war's H1): both guilds' full
    map with defenders, and under each map the attack table of the guild that hit
    it (see build_attacks / render_battlefield_section)."""
    our_idx = find_team_idx(result["guilds"], OUR_GUILD)
    boards = result.get("boards") or {}
    attack_tables, attacks_script = build_attacks(result, our_idx, boards)
    section = render_battlefield_section(result, our_idx, boards, attack_tables=attack_tables, attacks_script=attacks_script)
    if not section:
        return False
    body = section + _defense_modal_html([[e for e in result["battle_events"] if e.get("defender")]], result["players"], "../")
    opp = ", ".join(opponent_names(result, our_idx)) or slug
    back_link = back_link_html(f"{slug}.html", opp)
    html = render_page(
        nav_sub=f"war-{season}", nav_wars=(season, slug), title=f"Attaques · {opp}", asset_prefix="../", body=body, back_link=back_link,
        title_class="", header_extra="", header_action="", v=ASSETS_VERSION,
    )
    with open(os.path.join(DOCS_DIR, "wars", slug + "-strategie.html"), "w", encoding="utf-8") as f:
        f.write(html)
    return True


def render_season_page(season, wars_in_season, active_uids=frozenset()):
    wars_in_season = sorted(wars_in_season, key=lambda w: w["result"]["war_start"])

    display_names, averages, win_rate, tokens, buffs, maps_ = compute_wars_averages(wars_in_season)
    score_display_names, score_distributions = compute_score_distributions(wars_in_season)
    agg_events, agg_display_names = aggregate_relative_battle_events(wars_in_season)
    agg_milestones = aggregate_ms_milestones(wars_in_season)

    body = f'<div id="table-wrap">{render_history_table(wars_in_season)}</div>' + BAREME_EXPLAIN
    body += '<h2>Scores</h2>'
    body += render_average_chart(display_names, averages, win_rate, tokens, buffs, maps_, score_display_names, score_distributions, active_uids, scope="season", medicae=compute_medicae_reliability(wars_in_season), win_only=compute_win_only_rate(wars_in_season), fights=compute_fight_counts(wars_in_season))
    body += render_chronologie_section(agg_events, agg_milestones, agg_display_names, relative=True, n_wars=_n_event_wars(wars_in_season))

    header_action = ""
    back_link = back_link_html("../war.html", "War")
    html = render_page(nav_sub=f"war-{season}", nav_wars=(season, None), title=f"Guerre · saison {season}", asset_prefix="../", body=body, back_link=back_link, title_class="", header_extra="", header_action=header_action, v=ASSETS_VERSION)
    out_dir = os.path.join(DOCS_DIR, "seasons")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, f"{season}.html"), "w", encoding="utf-8") as f:
        f.write(html)


def compute_season_averages(seasons):
    """uid -> per-season [sum_pts, war_count], plus display names, overall
    totals/war-counts/averages across every war played on OUR_GUILD's team, an
    overall "win_rate" ((wins + finishes) / all 10 tokens per war, i.e.
    (win+finish) / (win+finish+fail+miss) -- a literal "chance of getting a
    positive outcome (win or finish) out of every token available", counting
    an unused token (miss) as a negative outcome just like a fail -- e.g. 6
    wins + 1 finish out of 10 tokens is a straightforward 70%), and the
    Tokens/Buffs/Maps point averages (summed across every war played, then
    divided by war_counts for Tokens/Buffs -- same denominator as the points
    average -- but by a separate maps_counts for Maps: legacy wars (see
    legacy_ranking.py) have no hard_cols/easy_cols at all, so the map bonus is
    unrecoverable there rather than legitimately zero; counting those wars in
    the denominator would understate the average instead of just excluding
    wars where the metric genuinely couldn't be scored).

    win_rate replaced an earlier "efficience" ratio ((fails + misses) /
    (wins + finishes)) shown inverted as "1 - efficience" -- that ratio
    compares fails+misses directly against wins+finishes rather than against
    the total tokens available, so a bad enough war (more fails+misses than
    wins/finishes) pushed it past 100%, showing as a nonsensical negative
    "success rate" (e.g. -22%). win_rate is a true fraction of an
    always-larger-or-equal denominator (win+fail+finish+miss, i.e. every
    token), so it can't leave the 0-100% range."""
    season_stats = defaultdict(dict)  # uid -> season -> [sum_pts, war_count]
    win_fail_finish_miss = defaultdict(lambda: [0, 0, 0, 0])
    tokens, buffs, maps_ = defaultdict(float), defaultdict(float), defaultdict(float)
    maps_counts = defaultdict(int)
    display_names = {}
    for season, wars_in_season in seasons.items():
        for w in wars_in_season:
            result = w["result"]
            our_idx = find_team_idx(result["guilds"], OUR_GUILD)
            hard_cols, easy_cols = result["hard_cols"], result["easy_cols"]
            maps_scored = bool(hard_cols or easy_cols)
            for uid, ps in result["player_stats"].items():
                if ps["team"] != our_idx or gone(uid):
                    continue
                entry = season_stats[uid].setdefault(season, [0.0, 0])
                entry[0] += ps["pts"]
                entry[1] += 1
                wffm = win_fail_finish_miss[uid]
                wffm[0] += ps["win"]
                wffm[1] += ps["fail"]
                wffm[2] += ps["finish"]
                wffm[3] += ps["miss"]
                reussites, buffs_pts, map_pts = compute_pts_breakdown(ps, hard_cols, easy_cols)
                tokens[uid] += reussites
                buffs[uid] += buffs_pts
                if maps_scored:
                    maps_[uid] += map_pts
                    maps_counts[uid] += 1
                display_names[uid] = result["players"].get(uid, {}).get("displayName", uid)

    totals = {uid: sum(s for s, _ in per_season.values()) for uid, per_season in season_stats.items()}
    war_counts = {uid: sum(c for _, c in per_season.values()) for uid, per_season in season_stats.items()}
    averages = {uid: totals[uid] / war_counts[uid] for uid in season_stats}
    tokens = {uid: v / war_counts[uid] for uid, v in tokens.items()}
    buffs = {uid: v / war_counts[uid] for uid, v in buffs.items()}
    maps_ = {uid: v / maps_counts[uid] for uid, v in maps_.items() if maps_counts[uid]}
    win_rate = {
        uid: ((win + finish) / (win + fail + finish + miss) if (win + fail + finish + miss) > 0 else 0.0)
        for uid, (win, fail, finish, miss) in win_fail_finish_miss.items()
    }
    return season_stats, display_names, totals, war_counts, averages, win_rate, tokens, buffs, maps_


def render_season_average_table(season_numbers, season_stats, display_names, averages, active_uids=frozenset(), war_rank=None):
    """Joueur x season table for the homepage: each season column shows the
    player's average points per war played that season (not the raw per-war
    results), plus the overall Moyenne across every war played. Rows are
    tagged data-uid/data-active so the "Joueurs actifs seulement" header
    toggle (active-toggle.js) can hide anyone not on the roster in the most
    recently recorded war, without needing a server round-trip."""
    thead_cells = ['<th class="rk">#</th>', "<th>Joueur</th>", "<th>Moyenne</th>"]  # the overall Moyenne comes first, then one column per season
    for season in season_numbers:
        thead_cells.append(f'<th data-href="seasons/{season}.html">Saison {season}</th>')  # a click in the column opens the season (row-link.js)
    thead = "".join(thead_cells)

    rounded_avg = {uid: round_pts(averages[uid]) for uid in season_stats}
    avg_lo, avg_hi = (min(rounded_avg.values()), max(rounded_avg.values())) if rounded_avg else (0, 0)

    # Each season column gets its own gradient bounds (like Moyenne already
    # had) rather than sharing one scale across every column -- a player's
    # single-season average and their all-time average don't live on the
    # same scale, so a shared bound would wash most seasons out to one end.
    season_values = {}
    season_bounds = {}
    for season in season_numbers:
        vals = {
            uid: round_pts(entry[0] / entry[1])
            for uid, per_season in season_stats.items()
            if (entry := per_season.get(season))
        }
        season_values[season] = vals
        season_bounds[season] = (min(vals.values()), max(vals.values())) if vals else (0, 0)

    body_rows = []
    for rank, uid in enumerate(sorted(season_stats, key=lambda u: -averages[u]), 1):
        badge = rosters_mod.table_badge("war", (war_rank or {}).get(uid), "")
        cells = [f'<td class="rk">{badge or rank}</td>', name_cell(uid, display_names[uid], ""),
                 f'<td{value_to_bg(rounded_avg[uid], avg_lo, avg_hi)} data-score="{uid}" title="Récap des saisons">{rounded_avg[uid]}</td>']
        for season in season_numbers:
            val = season_values[season].get(uid)
            if val is None:
                cells.append("<td>-</td>")
            else:
                lo, hi = season_bounds[season]
                cells.append(f"<td{value_to_bg(val, lo, hi)}>{val}</td>")
        is_active = "true" if uid in active_uids else "false"
        body_rows.append(f'<tr data-uid="{uid}" data-active="{is_active}"{player_row_attrs(uid, "")}>' + "".join(cells) + "</tr>")

    return f"""<div class="table-scroll"><table class="sortable">
  <thead><tr>{thead}</tr></thead>
  <tbody>{''.join(body_rows)}</tbody>
</table></div>"""


def render_metric_svg(metric_key, display_names, values, active_uids, fmt, ascending=False, id_suffix="", ties=None):
    """One inline SVG bar chart for a single metric, players sorted with the
    "best" value leftmost (highest first by default, or lowest first when
    `ascending` is set — e.g. for a lower-is-better metric, none currently
    used but kept as an option). Bars for players present in the most recent
    war are highlighted green to show who's currently active. id_suffix
    disambiguates the "active players only" variant rendered alongside the
    full one on index.html (see render_average_chart) so both can coexist
    without a duplicate SVG id. `ties` (uid -> number of fights the value is
    taken over) breaks the ties: at the same value, whoever played the most
    fights comes first."""
    ties = ties or {}
    order = sorted(values, key=lambda u: (values[u] if ascending else -values[u], -ties.get(u, 0)))
    if not order:
        return ""

    bar_width, gap = 22, 6
    left_pad = 40  # room for the leftmost rotated label so it isn't cropped by the viewBox edge
    chart_h, top_pad, bottom_pad = 220, 20, 130
    max_val = max(values.values())
    width = left_pad + gap + len(order) * (bar_width + gap)
    height = top_pad + chart_h + bottom_pad

    bars = []
    for i, uid in enumerate(order):
        val = values[uid]
        # Values can go negative (e.g. a success rate below 0% for someone who
        # failed more than their total token count); clamp the bar itself to
        # a minimum height of 0 since SVG rejects a negative height, while
        # still showing the real (possibly negative) number in the label.
        h = max(0.0, (val / max_val) * chart_h) if max_val else 0
        x = left_pad + gap + i * (bar_width + gap)
        y = top_pad + (chart_h - h)
        cx = x + bar_width / 2
        fill = "var(--bar-active)" if uid in active_uids else "var(--bar-muted)"
        bars.append(
            f'<rect class="chart-bar" data-uid="{uid}" x="{x:.1f}" y="{y:.1f}" '
            f'width="{bar_width}" height="{h:.1f}" rx="2" fill="{fill}"><title>{html_escape(display_names[uid])} · {fmt(val)}</title></rect>'
        )
        bars.append(f'<text data-uid="{uid}" x="{cx:.1f}" y="{y - 6:.1f}" class="chart-value">{fmt(val)}</text>')
        label_y = top_pad + chart_h + 12
        bars.append(
            f'<text data-uid="{uid}" x="{cx:.1f}" y="{label_y}" class="chart-label" '
            f'transform="rotate(-60 {cx:.1f} {label_y})">{html_escape(display_names[uid])}</text>'
        )

    return (
        f'<svg id="avg-chart-{metric_key}{id_suffix}" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'xmlns="http://www.w3.org/2000/svg">' + "".join(bars) + "</svg>"
    )


MEDICAE_SUBS = [("", "Tous les jetons"), ("2", "2 Medicae"), ("1", "1 Medicae"), ("0", "0 Medicae")]  # the sub-filters of "Fiabilité": the Medicae buffs on the token ...
OUTCOME_SUBS = [("", "Victoire ou finish"), ("w", "Victoire seulement")]  # ... and what counts as a success


def compute_medicae_reliability(wars_list):
    """Medicae buffs on the attack ("2" / "1" / "0") -> ({"": share of those tokens that won or finished, "w": share that won out of those that did not finish}, both by uid, and
    the same keys -> uid -> number of tokens the share is taken over). Only played tokens of wars with per-battle data count (an unused token has no buff, and the hand-transcribed wars have no battles)."""
    done, won, total, no_finish = (defaultdict(lambda: defaultdict(int)) for _ in range(4))
    for w in wars_list:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        for e in result["battle_events"]:
            if e["team"] != our_idx or gone(e["uid"]):
                continue
            n = str(e.get("buffs", {}).get("MS", 0))
            total[n][e["uid"]] += 1
            done[n][e["uid"]] += 0 if e["fail"] else 1
            won[n][e["uid"]] += 1 if e["tier"] == "win" else 0
            no_finish[n][e["uid"]] += 0 if e["tier"] == "finish" else 1
    # the win-only share leaves the finishes out of the tokens it is taken over (a win out of the wins and the fails)
    return {n: ({"": {u: done[n][u] / c for u, c in total[n].items()}, "w": {u: won[n][u] / c for u, c in no_finish[n].items() if c}},
                {"": dict(total[n]), "w": {u: c for u, c in no_finish[n].items() if c}}) for n in total}


def compute_fight_counts(wars_list):
    """uid -> (all the tokens, the tokens that were not finishes): what the "Fiabilité" shares of compute_wars_averages and compute_win_only_rate are taken over (their tie-break)."""
    every, no_finish = defaultdict(int), defaultdict(int)
    for w in wars_list:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        for uid, ps in result["player_stats"].items():
            if ps["team"] != our_idx or gone(uid):
                continue
            no_finish[uid] += ps["win"] + ps["fail"] + ps["miss"]
            every[uid] += ps["win"] + ps["fail"] + ps["miss"] + ps["finish"]
    return dict(every), dict(no_finish)


def compute_win_only_rate(wars_list):
    """uid -> wins / their tokens that were not finishes (an unused one counts against it): the odds of winning outside the finishes, the "Victoire seulement" twin of the win rate of compute_wars_averages."""
    wins, tokens = defaultdict(int), defaultdict(int)
    for w in wars_list:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        for uid, ps in result["player_stats"].items():
            if ps["team"] != our_idx or gone(uid):
                continue
            wins[uid] += ps["win"]
            tokens[uid] += ps["win"] + ps["fail"] + ps["miss"]
    return {u: wins[u] / n for u, n in tokens.items() if n}


def render_average_chart(
    display_names, averages, win_rate, tokens, buffs, maps_,
    score_display_names, score_distributions,
    active_uids=frozenset(), scope="global", medicae=None, win_only=None, fights=None,
):
    """Chip-toggled chart section: "Moyenne" (avg points, shown by default),
    "Scores" (per-player score variance -- median + Q1/Q3 box-plot on a fixed
    0-1600 y-axis, sitting right next to "Moyenne" per the user's request even
    though it's a different chart shape (box-plot vs bar) -- the .chips/
    .chart-scroll idiom doesn't care what's inside, it just shows/hides
    whichever div matches the active chip), "Fiabilité" ((wins + finishes) /
    all 10 tokens per war -- a literal chance-of-a-positive-outcome
    percentage, replacing an earlier unbounded "Efficience" ratio that could
    go negative, see compute_season_averages), and the Tokens/Buffs/Maps
    point averages (column-wise sums of the same breakdown shown in the
    per-war tables, divided by the number of wars counted -- same denominator
    as "Moyenne" itself), all rendered up front as static inline SVGs (no JS
    dependency beyond the show/hide toggle).

    The "scores" chart-scroll DIV is always emitted, even when
    score_distributions is empty (e.g. a season made up entirely of legacy
    wars, see legacy_ranking.py) -- same reasoning as the old standalone
    #chart-wrap-scores section it replaced: keeping every page's chart-wrap
    with an identical set of (metric, filter) keys is what lets
    page-transition.js's keyed sync (see transitionChart) always find a
    match regardless of which two pages are involved in a client-side nav.
    Only the "Scores" *chip button* is left out on a page with no per-battle
    data at all -- nothing to toggle to, so no point offering it."""
    if not averages:
        return ""

    moyenne_legend = {
        "war": "Points marqués dans cette guerre",
        "season": "Moyenne des scores cumulés sur la saison",
    }.get(scope, "Moyenne des scores cumulés au global")
    scores_legend = "Médiane et quartiles (25%-75%) des scores individuels par bataille"
    legends = {
        "moyenne": moyenne_legend,
        "scores": scores_legend,
        "victoire": "Probabilité de victoire ou finish sur un token",
        "tokens": "Moyenne des points accumulés grâce aux tokens (de 5pts à 10pts)",
        "buffs": "Moyenne des points accumulés en remportant une victoire sur une zone sous buff (MS: 2pts , Autres 0.5pts)",
        "maps": "Moyenne des points accumulés en remportant une victoire sur une map difficile (de 0.5pts à 2pts)",
    }
    # Chip labels, separate from the `legends`/data-metric keys above so the
    # internal "victoire" identifier (already threaded through
    # compute_wars_averages/compute_season_averages) doesn't need renaming
    # just because its user-facing label does.
    labels = {"moyenne": "Moyenne", "scores": "Scores", "victoire": "Fiabilité", "tokens": "Tokens", "buffs": "Buffs", "maps": "Maps"}

    metrics = [
        ("moyenne", averages, lambda v: str(round_pts(v)), False),
        ("victoire", win_rate, lambda v: f"{v * 100:.0f}%", False),
        ("tokens", tokens, lambda v: str(round_pts(v)), False),
        ("buffs", buffs, lambda v: str(round_pts(v)), False),
        ("maps", maps_, lambda v: str(round_pts(v)), False),
    ]

    # "scores" chip sits right after "moyenne" (per the user's request),
    # everything else keeps its existing order -- left out entirely when
    # this page has no per-battle score data to show (its chart-scroll DIV
    # still gets rendered below, just with nothing to switch to it).
    has_scores = any(score_distributions.values())
    chip_keys = ["moyenne", "scores", "victoire", "tokens", "buffs", "maps"] if has_scores else [
        "moyenne", "victoire", "tokens", "buffs", "maps"
    ]
    chips = "".join(
        f'<button type="button" class="chip{" active" if key == "moyenne" else ""}" data-metric="{key}" data-legend="{html_escape(legends[key])}">{html_escape(labels[key])}</button>'
        for key in chip_keys
    )

    charts = []
    for key, values, fmt, ascending in metrics:
        if key == "victoire":
            continue
        style = "" if key == "moyenne" else ' style="display:none"'
        svg = render_metric_svg(key, display_names, values, active_uids, fmt, ascending=ascending)
        charts.append(f'<div class="chart-scroll" data-metric="{key}"{style}>{svg}</div>')

    # "Fiabilité": one chart per choice of the two sub-filters; each carries its own legend
    pct = lambda v: f"{v * 100:.0f}%"
    for n, _ in MEDICAE_SUBS if medicae else MEDICAE_SUBS[:1]:
        for res, _ in OUTCOME_SUBS:
            what = "Victoire" if res else "Victoire ou finish"
            ties = None
            if n:
                rates, counts = medicae.get(n, ({}, {}))
                values = rates.get(res, {})
                ties = counts.get(res)
                names = {u: f"{display_names.get(u, u)} ({counts[res][u]})" for u in values}  # the number of tokens follows each name
                legend = f"{what}{', hors finishes,' if res else ''} sur les jetons joués avec {n} buff{'s' if n == '2' else ''} Medicae (entre parenthèses : nombre de jetons)"
            else:
                values, names = (win_only if res else win_rate) or {}, display_names
                ties = (fights or ({}, {}))[1 if res else 0]
                legend = "Probabilité de victoire sur un token, hors finishes" if res else f"Probabilité de {what.lower()} sur un token"
            svg = render_metric_svg("victoire", names, values, active_uids, pct, id_suffix=f"-ms{n}{res}", ties=ties)
            charts.append(f'<div class="chart-scroll" data-metric="victoire" data-ms="{n}" data-res="{res}" data-legend="{html_escape(legend)}" style="display:none">'
                          f'{svg or "<p class=mnone>Aucun jeton joué avec ce buff</p>"}</div>')

    def sub_row(cls, key, choices, label):
        buttons = "".join(f'<button type="button" class="lvl-chip {cls}" data-{key}="{v}" aria-pressed="{"false" if v else "true"}">{text}</button>' for v, text in choices)
        return f'<div class="chart-sub" role="group" aria-label="{label}" hidden>{buttons}</div>'

    subs = sub_row("ms-sub", "ms", MEDICAE_SUBS, "Buffs Medicae") if medicae else ""
    subs += sub_row("res-sub", "res", OUTCOME_SUBS, "Résultat compté")

    scores_svg = render_boxplot_svg(score_display_names, score_distributions, active_uids)
    charts.append(f'<div class="chart-scroll" data-metric="scores" style="display:none">{scores_svg}</div>')

    return (
        f'<div id="chart-wrap" class="chart-wrap"><div class="chips">{chips}</div>{subs}'
        f'{"".join(charts)}'
        f'<p class="chart-legend">{html_escape(legends["moyenne"])}</p></div>'
    )


def compute_quartiles(values):
    """(q1, median, q3) via linear interpolation between the two nearest
    ranks (same convention as numpy's/statistics's default "linear" method),
    for a non-empty list of raw values."""
    xs = sorted(values)
    n = len(xs)

    def pct(p):
        if n == 1:
            return xs[0]
        idx = p * (n - 1)
        lo = int(math.floor(idx))
        hi = min(lo + 1, n - 1)
        frac = idx - lo
        return xs[lo] + (xs[hi] - xs[lo]) * frac

    return pct(0.25), pct(0.5), pct(0.75)


def compute_score_distributions(wars_list):
    """uid -> list of individual battle scores (the same "adj" score used to
    classify win/fail/finish tiers in ranking.py, roughly 0-1600) across every
    battle OUR_GUILD's team played in wars_list, plus display names. Legacy
    wars (see legacy_ranking.py) carry no per-battle data at all -- only
    hand-transcribed aggregate counts -- so they simply contribute nothing
    here rather than a fabricated value."""
    display_names = {}
    scores = defaultdict(list)
    for w in wars_list:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        for uid, ps in result["player_stats"].items():
            if ps["team"] != our_idx or gone(uid):
                continue
            battle_scores = ps.get("scores")
            if battle_scores:
                scores[uid].extend(battle_scores)
            display_names[uid] = result["players"].get(uid, {}).get("displayName", uid)
    return display_names, scores


def render_boxplot_svg(display_names, distributions, active_uids, id_suffix=""):
    """One inline SVG "capsule" box-plot chart, sorted by descending median
    like the other metrics' "higher is better" bars. Unlike render_metric_svg,
    the y-axis is a FIXED 0-1600 domain (the raw battle score range, not the
    tier points) rather than auto-scaled to the data -- a fixed domain is what
    lets a "tight" box genuinely read as low variance at a glance, both
    against other players and across page navigations, instead of always
    being stretched to fill the chart. Gridlines/ticks are drawn for the same
    reason: a fixed domain only reads correctly with a reference scale,
    whereas the auto-scaled bar charts don't need one.

    Each player is a <g> "capsule": a thin min-max whisker (with small end
    caps) behind a filled, translucent, rounded Q1-Q3 box, capped with a bold
    solid median tick -- filled/rounded rather than the plain stroked-outline
    rect of a classic box-plot so it reads as a first-class chart idiom next
    to the site's existing pill-shaped chips/badges, not a spreadsheet
    artifact. The whole group gets a CSS hover glow (see .chart-box-group in
    style.css) driven by a per-group --accent custom property, so the glow
    color matches that player's own indigo/green regardless of active-roster
    state without needing a second CSS rule per color."""
    # Sorted by descending median first, then descending Q1, then descending
    # Q3 as tie-breakers (in that order) -- ties on the median alone are
    # common with a small, discrete set of possible battle scores, and
    # without a tie-breaker Python's sort would leave those players in
    # whatever order dict iteration happened to give them, so the chart's
    # ordering would look arbitrary/unstable across regenerations.
    def sort_key(u):
        q1, med, q3 = compute_quartiles(distributions[u])
        return (-med, -q1, -q3)

    order = sorted((uid for uid, vals in distributions.items() if vals), key=sort_key)
    if not order:
        return ""

    bar_width, gap = 22, 6
    left_pad = 40
    # Same chart_h/top_pad/bottom_pad as render_metric_svg -- the "scores"
    # chip lives in the same .chart-wrap as the bar-chart metrics, and
    # nothing constrains .chart-scroll's height, so a differently-sized SVG
    # here would resize the wrap (and push the legend/table below it) every
    # time the user switches chips.
    chart_h, top_pad, bottom_pad = 220, 20, 130
    y_max = 1600
    width = left_pad + gap + len(order) * (bar_width + gap)
    height = top_pad + chart_h + bottom_pad

    def y_of(v):
        return top_pad + chart_h - (max(0.0, min(v, y_max)) / y_max) * chart_h

    axis = []
    for tick in (0, 400, 800, 1200, 1600):
        ty = y_of(tick)
        axis.append(
            f'<line x1="{left_pad:.1f}" y1="{ty:.1f}" x2="{width:.1f}" y2="{ty:.1f}" '
            f'stroke="var(--border)" stroke-width="1"/>'
        )
        axis.append(f'<text x="{left_pad - 6:.1f}" y="{ty + 3:.1f}" class="chart-axis-label">{tick}</text>')

    bars = []
    for i, uid in enumerate(order):
        vals = distributions[uid]
        q1, med, q3 = compute_quartiles(vals)
        lo, hi = min(vals), max(vals)
        x = left_pad + gap + i * (bar_width + gap)
        cx = x + bar_width / 2
        color = "var(--bar-active)" if uid in active_uids else "var(--bar-muted)"
        y_lo, y_hi = y_of(lo), y_of(hi)
        y_q1, y_q3, y_med = y_of(q1), y_of(q3), y_of(med)
        cap_half = bar_width * 0.22

        bars.append(f'<g class="chart-box-group" data-uid="{uid}" style="--accent:{color}">')
        # Whisker first (drawn behind the box): full min-max spread, muted so
        # the eye lands on the box/median first and treats this as context.
        bars.append(
            f'<line class="chart-whisker" x1="{cx:.1f}" y1="{y_lo:.1f}" x2="{cx:.1f}" y2="{y_hi:.1f}" '
            f'stroke="var(--text-muted)" stroke-width="1.5" stroke-linecap="round"/>'
        )
        for cap_y in (y_lo, y_hi):
            bars.append(
                f'<line class="chart-whisker-cap" x1="{cx - cap_half:.1f}" y1="{cap_y:.1f}" '
                f'x2="{cx + cap_half:.1f}" y2="{cap_y:.1f}" stroke="var(--text-muted)" stroke-width="1.5" '
                f'stroke-linecap="round"/>'
            )
        bars.append(
            f'<rect class="chart-box" data-uid="{uid}" x="{x:.1f}" y="{y_q3:.1f}" '
            f'width="{bar_width}" height="{max(1.0, y_q1 - y_q3):.1f}" rx="7" fill="{color}" '
            f'fill-opacity="0.22" stroke="{color}" stroke-width="1.5"/>'
        )
        bars.append(
            f'<line class="chart-median" data-uid="{uid}" x1="{x + 3:.1f}" y1="{y_med:.1f}" '
            f'x2="{x + bar_width - 3:.1f}" y2="{y_med:.1f}" stroke="{color}" stroke-width="3" '
            f'stroke-linecap="round"/>'
        )
        label_y = top_pad + chart_h + 12
        bars.append(
            f'<text data-uid="{uid}" x="{cx:.1f}" y="{label_y}" class="chart-label" '
            f'transform="rotate(-60 {cx:.1f} {label_y})">{html_escape(display_names[uid])}</text>'
        )
        bars.append('</g>')

    return (
        f'<svg id="score-chart{id_suffix}" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'xmlns="http://www.w3.org/2000/svg">' + "".join(axis) + "".join(bars) + "</svg>"
    )


def war_recap(seasons, war_rank=None):
    """The data of the war "Récap des saisons" dialog (raid-attacks.js): per member and per season (latest first), and over all of them: the Fiabilité ((wins + finishes) /
    all the tokens, an unused one counting against it), the same with the victories only and the finishes left out of the tokens (the odds of winning outside the finishes), the same among the tokens played with 2, 1 and 0 Medicae (wars with per-battle data), and the median score
    of the tokens played (0-1600, like the "Scores" chart; None for the hand-transcribed wars, which have no scores). A share is [successes, tokens]."""
    def empty():
        return {"ok": 0, "win": 0, "tokens": 0, "nf": 0, "ms": {n: [0, 0] for n in ("2", "1", "0")}, "scores": [], "wars": 0}

    by_player = defaultdict(lambda: defaultdict(empty))  # uid -> season (None = all of them) -> counters
    for season, wars_in_season in seasons.items():
        for w in wars_in_season:
            result = w["result"]
            our_idx = find_team_idx(result["guilds"], OUR_GUILD)
            for uid, ps in result["player_stats"].items():
                if ps["team"] != our_idx or gone(uid):
                    continue
                for c in (by_player[uid][season], by_player[uid][None]):
                    c["ok"] += ps["win"] + ps["finish"]
                    c["win"] += ps["win"]
                    c["nf"] += ps["win"] + ps["fail"] + ps["miss"]
                    c["tokens"] += ps["win"] + ps["fail"] + ps["finish"] + ps["miss"]
                    c["scores"].extend(ps.get("scores") or [])
                    c["wars"] += 1
            for e in result["battle_events"]:
                n = str(e.get("buffs", {}).get("MS", 0))
                if e["team"] != our_idx or gone(e["uid"]) or n not in ("2", "1", "0") or e["uid"] not in by_player:
                    continue
                for c in (by_player[e["uid"]][season], by_player[e["uid"]][None]):
                    if e["tier"] != "finish":  # a finish is neither a win nor counted against the win odds
                        c["ms"][n][0] += 1 if e["tier"] == "win" else 0
                        c["ms"][n][1] += 1

    def row(c):
        return [[c["ok"], c["tokens"]], [c["win"], c["nf"]], c["ms"]["2"], c["ms"]["1"], c["ms"]["0"], round(statistics.median(c["scores"])) if c["scores"] else None, c["wars"]]

    players = {}
    for uid, per_season in by_player.items():
        rank = (war_rank or {}).get(uid) or {}
        players[uid] = {"k": rank.get("rank"), "of": rank.get("of"), "t": row(per_season[None]),
                        "s": [[n] + row(per_season[n]) for n in sorted((n for n in per_season if n is not None), reverse=True)]}
    return {"p": players}


def render_index(seasons, active_uids=frozenset(), war_rank=None):
    season_numbers = sorted(seasons.keys(), reverse=True)  # latest season first, like the Raid table
    season_stats, display_names, totals, war_counts, averages, win_rate, tokens, buffs, maps_ = compute_season_averages(seasons)
    all_wars_flat = [w for wars_in_season in seasons.values() for w in wars_in_season]
    score_display_names, score_distributions = compute_score_distributions(all_wars_flat)
    agg_events, agg_display_names = aggregate_relative_battle_events(all_wars_flat)
    agg_milestones = aggregate_ms_milestones(all_wars_flat)

    body = f'<div id="table-wrap">{render_season_average_table(season_numbers, season_stats, display_names, averages, active_uids, war_rank)}</div>' + BAREME_EXPLAIN
    body += ('<script type="application/json" id="war-recap-data">'
             + json.dumps(war_recap(seasons, war_rank), separators=(",", ":")) + "</script>")  # read by raid-attacks.js (the war recap dialog)
    body += '<h2>Scores</h2>'
    body += render_average_chart(display_names, averages, win_rate, tokens, buffs, maps_, score_display_names, score_distributions, active_uids, scope="global", medicae=compute_medicae_reliability(all_wars_flat), win_only=compute_win_only_rate(all_wars_flat), fights=compute_fight_counts(all_wars_flat))
    body += render_chronologie_section(agg_events, agg_milestones, agg_display_names, relative=True, n_wars=_n_event_wars(all_wars_flat))

    # Guild name sits where the breadcrumb back-link would on other pages --
    # same visual format (color/size), just not a link and with no arrow,
    # since index has nothing to navigate back to.
    guild_label = guild_crumb()

    html = render_page(
        title="War", asset_prefix="", body=body, back_link=guild_label,
        title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION,
    )
    with open(os.path.join(DOCS_DIR, "war.html"), "w", encoding="utf-8") as f:
        f.write(html)


def render_home(all_wars, seasons):
    """docs/index.html, the page the logo leads to: the guild's name over a wallpaper and one big card per section."""
    n_members = len(rosters_mod.load_rosters())
    raid_seasons = NAV_SEASONS["raid"]
    if GUILD == "ljp":
        cards = [
            ("raid.html", "Raid", f"{len(raid_seasons)} saisons, de S{min(raid_seasons)} à S{max(raid_seasons)}" if raid_seasons else "Dégâts par attaque, bosses et primes",
             "Records, analyses et suivi des métas"),
            ("war.html", "War", f"{len(seasons)} saisons, {len(all_wars)} guerres",
             "Classement, suivi des attaques et des défenses"),
            ("joueurs.html", "Joueurs", f"{n_members} membres", "Rosters, complétion des métas et flex"),
        ]
    else:  # no raid / war history for this guild: only the pages the rosters allow
        cards = [
            ("saison-prochaine.html", "Saison en cours", "Qui peut jouer quoi", "Les joueurs de la guilde, par boss et par prime"),
            ("metas.html", "Métas", "Complétion par boss", "Les métas de chaque boss et les joueurs qui les ont"),
            ("joueurs.html", "Joueurs", f"{n_members} membres", "Rosters, complétion des métas et flex"),
        ]
    body = '<div class="home-cards">' + "".join(
        f'<a class="home-card" href="{href}"><h2>{title}</h2><b>{html_escape(stat)}</b><p>{html_escape(text)}</p>'
        f'<span class="home-go">{ARROW_RIGHT}</span></a>'
        for href, title, stat, text in cards
    ) + "</div>"
    def home_of(key):  # the guilds' home pages: docs/index.html and docs/cabale/index.html
        return "index.html" if key == GUILD else ("cabale/index.html" if GUILD == "ljp" else "../index.html")

    switch = '<div class="guild-switch" role="group" aria-label="Guilde">' + "".join(
        f'<a href="{home_of(key)}"{" aria-current=page" if key == GUILD else ""}>{html_escape(name)}</a>' for key, name in GUILDS) + "</div>"
    html = render_page(
        nav_active="home", title=OUR_GUILD_LABEL, asset_prefix="", body=body, back_link=switch, title_class="hero-title",
        header_extra="", header_action="", v=ASSETS_VERSION,
    )
    with open(os.path.join(DOCS_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)


def render_strategy_index(all_wars):
    """docs/strategie.html: "Contre les meilleurs" -- the combined opponents' map, both sides, with the attacks under each map."""
    opp_html, opp_events, opp_players = render_opponent_map(all_wars)
    body = opp_html + _defense_modal_html(opp_events, opp_players, "")
    html = render_page(
        nav_active="strategy", page_kind="strategy", title="Attaques", asset_prefix="", body=body, back_link=back_link_html("war.html", "War"),
        title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION, bg="deathguard-plague",
    )
    with open(os.path.join(DOCS_DIR, "strategie.html"), "w", encoding="utf-8") as f:
        f.write(html)


ZONE_TIER_KEY = {label: key for key, (_name, _caps, labels) in ZONE_TIERS.items() for label in labels}  # zone label -> "hero" / "elite" / "veteran"
SIM_TIERS = [("hero", "Héros", "m"), ("elite", "Élite", "l"), ("veteran", "Vétéran", "e")]  # key, name, badge of the zone's higher rarity
SIM_ARCHETYPES = [  # the defenses' archetypes of the Simulation page: name, then its cores of two or three units (a machine of war counts). A line belongs to the first archetype
    # of which it holds all of one core; the first core is the one the page shows.
    ("Crimj", [["genesKelermorph", "genesPrimus"]]),  # Judh, Isaak (with or without Celestine)
    ("Psybomb", [["deathTyphus", "thousTerminator"],  # Typhus, Toth
                 ["deathTyphus", "spaceStormcaller"], ["deathTyphus", "emperLucius"], ["deathTyphus", "thousSekhetar"]]),  # Typhus with Njal, Lucius or Sekhetar Robot instead of Toth
    ("DA", [["darkaAzrael", "darkaHellblaster", "darkaTerminator"],  # Azrael, Sarquael, Baraqiel
            ["astraDreir", "darkaHellblaster", "darkaTerminator"]]),  # Dreir in Azrael's place
    ("Termis", [["astarLysander", "bloodTerminator"],  # Lysander, Cezare
                ["darkaHellblaster", "darkaTerminator"], ["bloodTerminator", "darkaTerminator"]]),  # Sarquael, Baraqiel; Cezare, Baraqiel (after DA: Azrael's teams have those two as well)
    ("Méchas", [["necroChronomancer", "orksWarboss", "necroReanimator"],  # Thothmek, Boss G (Gulgortz), Reanimator
                ["admecDestroyer", "necroPlasmancer", "necroReanimator"]]),  # Sy-gex, Thutmose, Reanimator
    ("DG", [["deathBlightlord", "deathRotbone", "blackAbaddon"],  # Maladus, Nauseous Rotbone, Abaddon
            ["deathBlightbringer", "deathBlightlord", "deathRotbone"],  # Corrodius, Maladus, Nauseous Rotbone
            ["blackAbaddon", "emperNoiseMarine", "worldKharn"]]),  # Abaddon, Shiron, Kharn
]


ARCHETYPE_ICONS = {"Crimj": "genesKelermorph", "Psybomb": "thousDaemonPrince", "Termis": "astarLysander", "Méchas": "necroChronomancer", "DG": "deathBlightlord", "DA": "darkaAzrael"}


def archetype_of(units, mow):
    """Index in SIM_ARCHETYPES of the first archetype a defense line belongs to, -1 for none (as simulation.js does)."""
    have = set(units) | ({mow} if mow else set())
    return next((i for i, (_, cores) in enumerate(SIM_ARCHETYPES) if any(have.issuperset(core) for core in cores)), -1)


ATTACK_ARCHETYPES = [  # the attacks' archetypes (filter of the Défenses page): name, unit whose portrait is the chip's logo, cores of two or three units (a machine of war
    # counts). An attack belongs to the first archetype it holds all of one core of.
    ("Blood Angels", "bloodDante", [["bloodMephiston", "bloodIntercessor", "bloodSanguinary"]]),  # Mephiston, Mataneo, Nicodemus
    ("GSC", "genesPatriarch", [["genesBiophagus", "genesKelermorph", "genesPrimus"]]),  # Hollan, Judh, Isaak
    ("Provocation", "votanUthar", [["votanUthar", "tyranTyrantGuard"]]),  # Uthar, Tyrant Guard
    ("Tyrannide", "tyranWingedPrime", [["tyranWingedPrime", "tyranParasite"], ["tyranWingedPrime", "tyranNeurothrope"], ["tyranWingedPrime", "genesPatriarch"],  # Winged Prime with Parasite, Neurothrope, Patermine
                                       ["tyranWingedPrime", "ultraApothecary"], ["tyranNeurothrope", "ultraApothecary"]]),  # ... or Incisus; Neurothrope, Incisus
    ("TS", "thousAhriman", [["thousInfernalMaster", "thousTzaangor", "thousAhriman"],  # Abraxas, Yazaghor, Ahriman
                            ["thousInfernalMaster", "thousTzaangor", "blackPossession"]]),  # Archimatos in Ahriman's place
    ("DG", "deathBlightlord", [["deathBlightlord", "deathRotbone"], ["deathBlightlord", "blackAbaddon"],  # Maladus with Nauseous Rotbone or Abaddon
                               ["blackAbaddon", "blackObliterator", "deathRotbone"]]),  # Abaddon, Volk, Nauseous Rotbone
    ("AdMech", "admecManipulus", [["admecManipulus", "admecMarshall", "admecRuststalker"]]),  # Actus, Tan Gi'da, Exitor-Rho
    ("Orks", "orksWarboss", [["orksRuntherd", "orksWarboss", "templHelbrecht"]]),  # Snotflogga, Gulgortz, Helbrecht
    ("Ragnar", "spaceBlackmane", [["spaceBlackmane", "tauAunShi"]]),  # Ragnar, Aun'Shi
    ("Astra", "astraYarrick", [["adeptHospitaller", "astraDreir", "astraYarrick"]]),  # Isabella, Dreir, Yarrick
    ("Tau", "tauCrisis", [["tauCrisis", "eldarMauganRa", "ultraCalgar"],  # Re'vas, Maugan Ra, Calgar
                          ["tauCrisis", "tauDarkstrider", "tauFarsight"]]),  # Re'vas, Darkstrider, Farsight
    ("Thutmose", "necroPlasmancer", [["custoTrajann", "necroPlasmancer"]]),  # Trajann, Thutmose (first: a team with Aesoth as well is a Thutmose one)
    ("Custodes", "custoTrajann", [["custoTrajann", "custoVexilusPraetor"]]),  # Trajann, Aesoth
    ("DA", "darkaAzrael", [["darkaHellblaster", "darkaTerminator"]]),  # Sarquael, Baraqiel
    ("Psybomb", "thousDaemonPrince", [["deathTyphus", "thousTerminator", "thousDaemonPrince"]]),  # Typhus, Toth, Z'Kar
]


def attack_archetype_of(units, mow):
    """Index in ATTACK_ARCHETYPES of an attack, -1 for none."""
    have = set(units) | ({mow} if mow else set())
    return next((i for i, (_, _, cores) in enumerate(ATTACK_ARCHETYPES) if any(have.issuperset(core) for core in cores)), -1)


# The one character that stands for an archetype on the player pages (first column), and the label shown for it when it is not the archetype's own name
WAR_ANCHORS = {  # per group, the character that leads an archetype (and is always in its Core): in all its teams, variants included, and the most specific to it (the largest share of the teams that field it are of this archetype)
    "def": {"Crimj": "genesPrimus", "Psybomb": "deathTyphus", "DA": "darkaAzrael", "Termis": "bloodTerminator", "Méchas": "necroChronomancer", "DG": "deathBlightlord"},  # Isaak, Typhus, Azrael, Cezare, Thothmek, Maladus
    "att": {"Blood Angels": "bloodMephiston", "GSC": "genesKelermorph", "Provocation": "votanUthar", "Tyrannide": "tyranWingedPrime", "TS": "thousInfernalMaster", "DG": "deathBlightlord", "AdMech": "admecMarshall",
            "Orks": "templHelbrecht", "Ragnar": "spaceBlackmane", "Astra": "astraYarrick", "Tau": "tauCrisis", "Thutmose": "necroPlasmancer", "Custodes": "custoTrajann", "DA": "darkaAzrael", "Psybomb": "thousTerminator"},
}  # (attack: Mephiston, Judh, Winged Prime, Abraxas, Maladus, Tan Gi'da, Helbrecht, Ragnar, Yarrick, Re'vas, Trajann, Azrael, Toth)
WAR_LABELS = {"TS": "Psy", "Blood Angels": "BA"}
WAR_CORE_SHARE, WAR_FLEX_SHARE, WAR_FLEX_MAX = 50, 10, 6  # player pages: a character is Core from this share of an archetype's teams, Flex from that one ...
WAR_FLEX_TEAMS = 2  # ... provided it is seen in at least this many teams (7 % of 15 teams is one team)
WAR_MOW_SHARE, WAR_MOW_MAX = 10, 4  # machines of war listed (their own column)
WAR_METAS_SINCE = 27  # first season counted
WAR_TOP = {"TC": 20, "BR": 25, "JP": 5, "RC": 10}  # the guilds counted, and how many of their best players: the ones with the best average points per war since WAR_METAS_SINCE ...
WAR_TOP_MIN_WARS = {"TC": 1, "BR": 1, "JP": 3, "RC": 1}  # ... with this many wars at least (the opponents have only been met once or twice each: Ti'lath's Changers in one war, Red Corsairs in two)


def war_archetype_units(all_wars):
    """What the guilds we compare ourselves to (the combined opponents, not ours) really field in the defense and attack archetypes, for the player pages:
    {"guilds": short names of those that have teams here, "groups": [(title, [(archetype, number of teams, Core, Flex, machines of war)])]}, each of the three lists being
    [(unit id, % of the teams)]. A defense team counts once per war (however many tokens it took), an attack team once per attack token (won or not, the opponents'
    best players being the ones that attack). Core is sorted by share. Only the seasons from WAR_METAS_SINCE on."""
    defense, attack, seen, mows = {}, [], set(), set()
    name_of = lambda result, uid: result["players"].get(uid, {}).get("displayName", uid)

    def guild_codes(result, our_idx):  # team -> short name of the guilds counted: TC, BR (all their players), JP and RC (their best ones, see below)
        out = {}
        for t, info in result["guilds"].items():
            if t == our_idx:
                out[t] = "JP"
            elif "Red Corsairs" in info["name"]:
                out[t] = "RC"
            elif _is_combined_opponent(info["name"]):
                code = next((v for k, v in (("Ti'lath", "TC"), ("Bloody Rose", "BR")) if k in info["name"]), None)
                if code:
                    out[t] = code
        return out

    points = defaultdict(lambda: [0, 0])  # (guild, uid) -> [points, wars] over the seasons counted
    for w in all_wars:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        if our_idx is None or w["season"] < WAR_METAS_SINCE:
            continue
        codes = guild_codes(result, our_idx)
        for uid, ps in result["player_stats"].items():
            if codes.get(ps["team"]) in WAR_TOP and not (ps["team"] == our_idx and gone(uid)):
                points[(codes[ps["team"]], uid)][0] += ps["pts"]
                points[(codes[ps["team"]], uid)][1] += 1
    top = {code: {uid for _, uid in sorted(((p / n, uid) for (c, uid), (p, n) in points.items() if c == code and n >= WAR_TOP_MIN_WARS[code]), reverse=True)[:k]} for code, k in WAR_TOP.items()}
    for w in all_wars:
        result = w["result"]
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        if our_idx is None or w["season"] < WAR_METAS_SINCE:
            continue
        short = guild_codes(result, our_idx)
        counted = lambda team, uid: uid in top.get(short.get(team), ())  # the best players of the guilds counted
        for e in result["battle_events"]:
            if not e.get("defender") or not e.get("att_units"):
                continue
            mows.update(m for m in (e["att_mow"], e["mow"]) if m)
            board = (result.get("boards") or {}).get(e["zone"], "")
            if counted(e["team"], e["uid"]):  # every attack counts, won or not
                attack.append((set(e["att_units"]) | ({e["att_mow"]} if e["att_mow"] else set()),
                               [name_of(result, e["uid"]), short[e["team"]], w["season"], w["war_number"], w["slug"], e["tier"], round(e["adj"]), list(e["att_units"]), e["att_mow"] or "",
                                name_of(result, e["defender"]), list(e["units"]), e["mow"] or "", board, e["createdOn"]]))
                seen.add(short[e["team"]])
            def_team = next(t for t in result["guilds"] if t != e["team"])
            if counted(def_team, e["defender"]):
                team = frozenset(e["units"]) | ({e["mow"]} if e["mow"] else set())
                key = (w["slug"], e["defender"], e["zone"], team)
                if key not in defense:  # [player, guild, season, war, slug, map, units, MoW, attacks suffered, of which won]
                    defense[key] = (team, [name_of(result, e["defender"]), short[def_team], w["season"], w["war_number"], w["slug"], board, list(e["units"]), e["mow"] or "", 0, 0, e["createdOn"]])
                defense[key][1][8] += 1
                defense[key][1][9] += 1 if e["tier"] == "win" else 0
                seen.add(short[def_team])

    examples = {}  # "d:<archetype>" / "a:<archetype>" -> the lines seen, latest first (the dialog of a row of the table)

    def rows(items, archetypes, anchors, kind):  # items: [(team, line)]; archetypes: [(name, cores)]
        out = []
        first = {}  # a team belongs to the first archetype of the list it matches, like the filters of the Défenses and Simulation pages
        for t, line in items:
            first.setdefault(next((i for i, (_, cores) in enumerate(archetypes) if any(t.issuperset(c) for c in cores)), -1), []).append((t, line))
        for i, (name, cores) in enumerate(archetypes):
            lines = first.get(i, [])
            matching = [t for t, _ in lines]
            if not matching:
                continue
            examples[f"{kind}:{WAR_LABELS.get(name, name)}"] = [line[:-1] for _, line in sorted(lines, key=lambda x: -x[1][-1])]  # (the date only sorts)
            share = Counter(u for t in matching for u in t)
            ranked = [(u, round(100 * n / len(matching))) for u, n in sorted(share.items(), key=lambda kv: (-kv[1], kv[0]))]
            chars = [x for x in ranked if x[0] not in mows]
            anchor = next((x for x in chars if x[0] == anchors[name]), (anchors[name], 0))
            chars = [x for x in chars if x is not anchor]  # the anchor has its own column
            core = sorted([x for x in chars if x[1] >= WAR_CORE_SHARE] + [anchor], key=lambda x: (-x[1], x is not anchor))[:5]  # by share, the archetype's character first among equals; a team holds 5 characters at most
            chars = [x for x in chars if x not in core]
            out.append((WAR_LABELS.get(name, name), len(matching), core,
                        [x for x in chars if x[1] >= WAR_FLEX_SHARE and share[x[0]] >= WAR_FLEX_TEAMS and x not in core][:WAR_FLEX_MAX],
                        [x for x in ranked if x[0] in mows and x[1] >= WAR_MOW_SHARE][:WAR_MOW_MAX]))
        return sorted(out, key=lambda r: -r[1])  # the most seen first

    groups = [("Archétypes défense", rows(list(defense.values()), SIM_ARCHETYPES, WAR_ANCHORS["def"], "d")),
              ("Archétypes attaque", rows(attack, [(name, cores) for name, _, cores in ATTACK_ARCHETYPES], WAR_ANCHORS["att"], "a"))]
    labels = {c: f"top {k} {c}" for c, k in WAR_TOP.items()}
    return {"since": WAR_METAS_SINCE, "guilds": [labels[c] for c in WAR_TOP if c in seen], "groups": groups, "examples": examples, "top": top}


def write_war_archetypes_data(war_metas):
    """docs/data/war-archetypes.json, what the dialog of a row of the Méta War table (metas.js) reads when it is clicked: "e" the lines seen of each archetype ("d:<name>" a
    defense: player, guild, season, war number, war slug, map, units, MoW, attacks suffered, of which won (not shown any more); "a:<name>" an attack: player, guild, season, war number, war slug, outcome,
    score, units, MoW, defender, defender's units, MoW, map), "u" the units' names and art, "b" the maps' names and art. Sets war_metas["data"] to the file's path with a version."""
    if not war_metas:
        return
    units, boards = set(), set()
    for key, lines in war_metas["examples"].items():
        for ln in lines:
            if key[0] == "d":
                units.update(ln[6]); units.update([ln[7]] if ln[7] else []); boards.add(ln[5])
            else:
                units.update(ln[7]); units.update(ln[10]); units.update(x for x in (ln[8], ln[11]) if x); boards.add(ln[12])
    out = {"e": war_metas["examples"],
           "u": {u: [UNITS_DB[u]["name"], UNITS_DB[u]["image"]] for u in sorted(units) if u in UNITS_DB},
           "b": {b: [MAPS_DB[b]["name"], MAPS_DB[b]["image"]] for b in sorted(boards) if b in MAPS_DB}}
    blob = json.dumps(out, separators=(",", ":"), ensure_ascii=False)
    os.makedirs(os.path.join(DOCS_DIR, "data"), exist_ok=True)
    with open(os.path.join(DOCS_DIR, "data", "war-archetypes.json"), "w", encoding="utf-8") as f:
        f.write(blob)
    war_metas["data"] = "data/war-archetypes.json?v=" + hashlib.md5(blob.encode("utf-8")).hexdigest()[:8]


def build_simulation_data(all_wars):
    """Every attack of ours and of the opponents of the Attaques page (the combined guilds), compactly, for the Simulation page: [map, level, defense units (sorted), defense MoW,
    attacking units, attacking MoW, outcome (w / f / x), score, war, line rarity, defense units in lineup order, attacker, attacker's guild]. The lookup tables (units, maps, wars,
    players, guilds) are indexed by the rows."""
    units, maps, wars, players, guilds, rows = {}, {}, {}, {}, {}, []

    def idx(table, key):
        if key not in table:
            table[key] = len(table)
        return table[key]

    for w in all_wars:
        result = w["result"]
        boards = result.get("boards") or {}
        our_idx = find_team_idx(result["guilds"], OUR_GUILD)
        if our_idx is None or not boards or not result.get("battle_events"):
            continue
        war_tag = f'S{w["season"]} G{w["war_number"]}' if w.get("war_number") else f'S{w["season"]}'
        for e in result["battle_events"]:
            if not e.get("defender"):
                continue
            guild = OUR_GUILD_LABEL if e["team"] == our_idx else result["guilds"][e["team"]]["name"]
            if e["team"] != our_idx and not _is_combined_opponent(guild):
                continue  # the guilds of the Attaques page: ours and the combined opponents
            board = boards.get(e["zone"])
            level = ZONE_TIER_KEY.get(ZONE_LABELS.get(e["zone"], e["zone"]))
            if not board or board not in MAPS_DB or not level or not e["units"] or not e["att_units"]:
                continue
            rows.append([
                idx(maps, board), [k for k, *_ in SIM_TIERS].index(level),
                sorted(idx(units, u) for u in e["units"]), idx(units, e["mow"]) if e["mow"] else -1,
                [idx(units, u) for u in e["att_units"]], idx(units, e["att_mow"]) if e["att_mow"] else -1,
                {"win": "w", "finish": "f", "fail": "x"}.get(e["tier"], "u"), round(e["adj"]), idx(wars, war_tag), e.get("rar", ""),
                [idx(units, u) for u in e["units"]],
                idx(players, result["players"].get(e["uid"], {}).get("displayName", e["uid"])), idx(guilds, guild),
            ])
    arch = [[name, [[idx(units, u) for u in core] for core in cores]] for name, cores in SIM_ARCHETYPES]  # (before the units table is read, so that their ids are in it)
    return {
        "u": [[UNITS_DB[u]["name"], UNITS_DB[u]["image"]] if u in UNITS_DB else [u, ""] for u in units],
        "m": [[b, MAPS_DB[b]["name"], MAPS_DB[b]["image"]] for b in maps],
        "w": list(wars), "p": list(players), "g": list(guilds), "t": [[k, name, badge] for k, name, badge in SIM_TIERS], "r": rows,
        "a": arch,
    }


def render_simulation_page(all_wars):
    """docs/simulation.html (the first item of the War menu): pick a map and a level, pick the defense to face among the ones met most often over every
    captured war, and get the attacks that beat it (ours and the Attaques page's guilds'), best score first, with a preview of the map -- all computed in the page (simulation.js)
    from the compact blob of build_simulation_data."""
    data = build_simulation_data(all_wars)
    if not data["r"]:
        return
    blob = '<script type="application/json" id="sim-data">' + json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/") + "</script>"
    body = (
        '<div id="sim" class="sim"><section class="sim-step" id="sim-map"><h2><span class="sim-n">1</span>Map</h2><div class="sim-maps"></div></section>'
        '<section class="sim-step" id="sim-def" hidden><h2><span class="sim-n">2</span>Défense à affronter</h2><div class="sim-list"></div></section>'
        '<section class="sim-step" id="sim-atk" hidden><h2><span class="sim-n">3</span>Équipe</h2>'
        '<div class="sim-modes" role="group" aria-label="Mode">'
        '<button type="button" class="map-chip sim-mode-btn" data-mode="rec" aria-pressed="true"><b>Conseillée</b><small>les attaques déjà victorieuses</small></button>'
        '<button type="button" class="map-chip sim-mode-btn" data-mode="custom" aria-pressed="false" title="Choisir soi-même ses 5 personnages et sa machine dans son roster"><b>Personnalisée</b><small>mon roster</small></button></div>'
        '<div class="sim-atk-grid"><div class="sim-list"></div><aside class="sim-preview" aria-label="Aperçu de la map"></aside></div></section></div>'
        + blob + f'<script src="assets/roster-picker.js?v={ASSETS_VERSION}"></script><script src="assets/simulation.js?v={ASSETS_VERSION}"></script>'
    )
    html = render_page(
        nav_active="sim", page_kind="strategy", title="Simulation", asset_prefix="", body=body, back_link=back_link_html("war.html", "War"),
        title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION, bg="deathguard-plague",
    )
    with open(os.path.join(DOCS_DIR, "simulation.html"), "w", encoding="utf-8") as f:
        f.write(html)


def render_simulation_board_page():
    """docs/simulation-board.html: the page the Simulation preview opens (sim-board.js): the war map with its real hex grid and the two teams on it, the characters can be moved.
    The address (#m=<board>&a=<units>&d=<units>...) says what to show; the page only needs the units' names and portraits, embedded here (data/units.json)."""
    try:
        with open(os.path.join(ROOT, "data", "unit_rules.json"), encoding="utf-8") as f:
            rules = json.load(f)  # movement, reach and traits of the characters (scripts/unit_rules.py)
    except OSError:
        rules = {}
    if not rosters_mod.UNIT_RELIC:
        rosters_mod.apply_default_relics()
    # per unit: name, portrait, its rules / stats (data/unit_rules.json) and the relic it carries at the mythic level, as far as the metas and the rosters show
    units = {u: [v["name"], v["image"], rules.get(u, {})] + ([[rosters_mod.UNIT_RELIC[u], rosters_mod.RELIC_NAMES.get(rosters_mod.UNIT_RELIC[u], rosters_mod.UNIT_RELIC[u])]] if u in rosters_mod.UNIT_RELIC else [])
             for u, v in UNITS_DB.items()}
    units["_pierce"] = rules.get("_pierce", {})  # damage profile -> the % of the armour it ignores
    units["_summons"] = rules.get("_summons", {})  # the units the abilities summon (decoys, neophytes ...)
    units["_tv"] = rules.get("_tv", {})  # the numbers of the traits, the terrain and the elevation
    units["_items"] = rules.get("_items", {})  # the stats of the items by level (the items of a roster)
    blob = '<script type="application/json" id="sb-units">' + json.dumps(units, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/") + "</script>"
    body = '<div class="rp sb" id="sb"><p class="mnone">Chargement de la simulation…</p></div>' + blob + f'<script src="assets/hex-rules.js?v={ASSETS_VERSION}"></script><script src="assets/sim-board.js?v={ASSETS_VERSION}"></script>'
    html = render_page(nav_active="sim", page_kind="replay", title="Simulation", asset_prefix="", body=body, back_link=back_link_html("simulation.html", "Simulation"),
                       title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION)
    with open(os.path.join(DOCS_DIR, "simulation-board.html"), "w", encoding="utf-8") as f:
        f.write(html)


def render_defenses_page(all_wars):
    """docs/defenses.html (War > Défenses): for every map, the best defensive teams seen over all captured wars."""
    by_map_html, by_map_events, by_map_players = render_defense_by_map(all_wars)
    body = by_map_html + _defense_modal_html(by_map_events, by_map_players, "")
    html = render_page(
        nav_active="defenses", page_kind="strategy", title="Défenses", asset_prefix="", body=body,
        back_link=back_link_html("war.html", "War"), title_class="hero-title", header_extra="", header_action="",
        v=ASSETS_VERSION, bg="deathguard-plague",
    )
    with open(os.path.join(DOCS_DIR, "defenses.html"), "w", encoding="utf-8") as f:
        f.write(html)


def player_background(war, raid):
    """Backdrop of a player's page: the top of the guild war ranking gets the War pages' picture (1st) or the Stratégie /
    Défenses one (2nd to 4th), the top of the raid ranking the Raid pages' picture (1st) or the Boss pages' one (2nd to 5th); everybody else the
    default Joueurs picture. War takes priority."""
    w, r = (war or {}).get("rank"), (raid or {}).get("rank")
    if w == 1:
        return "war-1"
    if w in (2, 3, 4):
        return "war-podium"
    if r == 1:
        return "raid-1"
    if r in (2, 3, 4, 5):
        return "raid-podium"
    return ""


def compute_medals(seasons):
    """uid -> the data behind the medals (see medals.py): median battle score, reliability and raid boss podiums."""
    all_wars_flat = [w for ws in seasons.values() for w in ws]
    _, scores = compute_score_distributions(all_wars_flat)
    win_rate = compute_season_averages(seasons)[5]
    members = {r["uid"] for r in rosters_mod.load_rosters()}
    return medals_mod.compute(scores, win_rate, members)


def _ord(n):
    return "1er" if n == 1 else f"{n}e"


def _top5(values, members, tiebreak=None):
    """uid -> rank (1 = highest, ties share a rank) of the current members, and how many members have a value. `tiebreak` (uid -> number) orders the
    players whose values are equal (the median of a war score stops at the 1600 cap, many players share it)."""
    vals = {u: v for u, v in values.items() if u in members and v is not None}
    key = {u: (v, (tiebreak or {}).get(u, 0)) for u, v in vals.items()}
    ranks = {u: 1 + sum(1 for w in key.values() if w > k) for u, k in key.items()}
    return ranks, len(vals)


BOMB_ART = {"max": "badges/bomb.webp", "min": "badges/poop.webp"}  # docs/assets/badges/: icons of the game (bomb, guild wars emblem, trophy, power fist, XP book) and two made ones (poop emoji, whale emoji in the power-level frame)
WAR_ART = {"Fiabilité en war": "badges/guildwars.webp", "Médiane en war": "badges/achievements.webp", "Téméraire en war": "badges/power.webp"}


def compute_badges(seasons, medals):
    """uid -> the badges shown at the top of the player page (see rosters.render_medals), all greyed out until earned, in two lines: the biggest / smallest bomb of a
    season (row 0), then the five best of each of the main metas, the five most reliable, with the highest median and most daring (mean points
    of buffs + maps per war) in war, more than 100 mythic XP books and the five biggest accounts by power (row 1). {caption, sub (the tooltip), tier (the rank 1-5 of a top-five badge, 0 = generic grey frame), text / art (the inside, left
    empty while there is no asset)}."""
    rosters = rosters_mod.load_rosters()
    members = {r["uid"] for r in rosters}
    out = defaultdict(list)
    bombs = medals_mod.bomb_records()
    for key, caption in (("max", "Plus grosse bombe de la saison"), ("min", "Plus petite bombe de la saison")):  # these add up: the count shows under the icon
        for r in rosters:
            ss = bombs[key].get(r["uid"])
            if ss:
                out[r["uid"]].append({"caption": caption, "sub": f"{len(ss)} fois · " + ", ".join(f"S{x}" for x in sorted(ss, reverse=True)), "text": f"×{len(ss)}", "row": 0, "art": BOMB_ART[key]})
            else:
                out[r["uid"]].append({"caption": caption, "sub": "Jamais", "earned": False, "row": 0, "art": BOMB_ART[key]})
    meta_all = rosters_mod.meta_ranks(rosters)
    mythics = {}
    for r in rosters:
        uid = r["uid"]
        mythics[uid] = next((b["amount"] for b in (r["inventory"].get("xpBooks") or []) if b["rarity"] == "Mythic"), 0)
        for team, _roles in rosters_mod.RAID_METAS:
            uid_art = rosters_mod.META_ICON.get(team)
            rank, key, of = meta_all[uid][team]
            out[uid].append({"caption": f"Méta {team}", "sub": f"{_ord(rank)} sur {of} · Core {key // 1000} % · Flex {key % 1000} %" + ("" if rank <= 5 else " · top 5 requis"),
                             "tier": rank if rank <= 5 else 0, "earned": rank <= 5, "art": f"units/{uid_art}.webp" if uid_art else None})
    _, _, _, _, averages, win_rate, _, buffs, maps_ = compute_season_averages(seasons)
    for caption, values, fmt, tiebreak in (
        ("Fiabilité en war", {u: (medals.get(u) or {}).get("reliability") for u in members}, lambda v: f"{100 * v:.0f} % de jetons réussis", None),
        ("Médiane en war", {u: (medals.get(u) or {}).get("median") for u in members}, lambda v: f"médiane {v:.0f}", averages),  # equal medians (the 1600 cap): the average points per war decide
        ("Téméraire en war", {u: buffs.get(u, 0) + maps_.get(u, 0) for u in members if u in buffs or u in maps_}, lambda v: f"{v:.1f} pts de buffs et de maps par guerre", None),
    ):
        ranks, of = _top5(values, members, tiebreak)
        for r in rosters:
            uid = r["uid"]
            rank = ranks.get(uid)
            if rank is None:
                out[uid].append({"caption": caption, "sub": "Pas de donnée", "earned": False, "art": WAR_ART[caption], "frameless": True, "href": "war.html"})
            else:
                out[uid].append({"caption": caption, "sub": f"{_ord(rank)} sur {of} · {fmt(values[uid])}" + ("" if rank <= 5 else " · top 5 requis"),
                                 "tier": rank if rank <= 5 else 0, "earned": rank <= 5, "art": WAR_ART[caption], "frameless": True, "href": "war.html"})
    for uid, mythic in mythics.items():
        out[uid].append({"caption": "Plus de 100 bouquins mythiques", "sub": f"{mythic} en stock" + ("" if mythic > 100 else " · pas encore"), "earned": mythic > 100,
                          "art": "badges/books.webp", "frameless": True})
    # the five biggest accounts: the account's power level (coarse, 75-77 at the top), equal levels ordered by the total XP of their characters
    size = {r["uid"]: (r["power"], sum(u.get("xp") or 0 for u in r["units"])) for r in rosters}
    for r in rosters:
        rank = 1 + sum(1 for v in size.values() if v > size[r["uid"]])
        out[r["uid"]].append({"caption": "Plus gros comptes en puissance", "sub": f"{_ord(rank)} sur {len(size)} · puissance {size[r['uid']][0]}"
                              + ("" if rank <= 5 else " · top 5 requis"), "tier": rank if rank <= 5 else 0, "earned": rank <= 5, "art": "badges/whale.webp", "frameless": True})
    return out


def compute_war_rank(seasons, active_uids):
    """uid -> {rank, of, avg, wars} for the current members (players of the latest war), ranked by their overall average
    points per war: the same order as the general ranking table on the index page."""
    _, display_names, _, war_counts, averages, *_ = compute_season_averages(seasons)
    members = sorted((u for u in averages if u in active_uids), key=lambda u: (-averages[u], display_names.get(u, "").lower()))
    played = defaultdict(set)  # uid -> seasons in which they fought for our guild
    for season, ws in seasons.items():
        for w in ws:
            our = find_team_idx(w["result"]["guilds"], OUR_GUILD)
            for uid, ps in w["result"]["player_stats"].items():
                if ps["team"] == our:
                    played[uid].add(season)
    return {u: {"rank": i, "of": len(members), "avg": round_pts(averages[u]), "wars": war_counts.get(u, 0), "seasons": len(played[u])}
            for i, u in enumerate(members, 1)}


def _fmt_rel(x):
    """Relative damage as a signed percentage with a decimal comma: 0.123 -> "+12,3 %"."""
    return f"{100 * x:+.1f} %".replace(".", ",")


def raid_names(all_wars, rosters):
    """uid -> display name: members by their current in-game name, former members by their last name seen in a war."""
    names = {}
    for w in all_wars:
        for uid, p in w["result"].get("players", {}).items():
            if p.get("displayName"):
                names[uid] = p["displayName"]
    for r in rosters:
        names[r["uid"]] = r["name"]
    return names


RAID_EXPLAIN = ('<p class="raid-explain">Dégâts par attaque relativement à la moyenne de la guilde sur la saison, sans finishs, à partir de Legendary 4. '
                'Une saison compte 27 jetons : chaque jeton non joué est un jeton perdu et retire 1/27 des dégâts du score de la saison</p>')
BOSS_EXPLAIN = '<p class="raid-explain">Dégâts par attaque relativement à la moyenne de la guilde sur la saison, sans finishs, à partir de Legendary 4</p>'  # no lost tokens here: per boss, per attack; the individual boss pages have no text


def write_raid_data():
    """docs/data/raid-<season>.json (every L4 / L5 / M1-M3 attack of the season, see medals.season_attacks) and docs/data/raid-meta.json (unit and boss
    names / art): what the attack dialogs of the raid tables (raid-attacks.js) read when a cell is clicked."""
    attacks = medals_mod.season_attacks()
    out_dir = os.path.join(DOCS_DIR, "data")
    os.makedirs(out_dir, exist_ok=True)
    used = set()
    for season, rows in attacks.items():
        arr = []
        for a in rows:
            used.update(a["heroes"])
            if a["mow"]:
                used.add(a["mow"])
            arr.append([a["uid"], a["key"], a["lvl"], a["tier"], a["dmg"], a["kind"], None if a["rel"] is None else round(a["rel"], 6), a["heroes"], a["mow"], a["at"], a["map"]])
        with open(os.path.join(out_dir, f"raid-{season}.json"), "w", encoding="utf-8") as f:
            json.dump({"a": arr}, f, separators=(",", ":"))
    unit_names = rosters_mod._unit_names()
    meta = {"units": {u: unit_names.get(u, u) for u in sorted(used)},
            "bosses": {sl["key"]: {"n": sl["name"].split(" (")[0], "a": sl["art"]} for sl in medals_mod.slots()}}
    with open(os.path.join(out_dir, "raid-meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))


def render_raid_pages(all_wars):
    """docs/raid.html (members x seasons, relative damage; column heads link to the seasons) and docs/raid/<season>.html (everybody
    who played the season x bosses, relative damage per boss)."""
    rosters = rosters_mod.load_rosters()
    if not rosters or not medals_mod.season_files():
        return
    write_raid_data()
    members = {r["uid"]: r for r in rosters}
    names = raid_names(all_wars, rosters)
    seasons = medals_mod.raid_seasons()
    ranking = medals_mod.raid_ranking(set(members))
    slots = {slot["key"]: slot for slot in medals_mod.slots()}
    os.makedirs(os.path.join(DOCS_DIR, "raid"), exist_ok=True)

    # --- global page: members ordered by their average season rank, one column per season (latest first) -------------------
    season_order = sorted(seasons, reverse=True)
    bounds = {}
    for n in season_order:
        vals = [p["score"] for u, p in seasons[n]["players"].items() if u in members]
        bounds[n] = (min(vals), max(vals)) if vals else (0, 0)
    head = ['<th class="rk">#</th>', "<th>Joueur</th>", "<th>Saisons</th>", '<th title="Moyenne des scores de toutes les saisons">Score</th>',
            '<th title="Jetons non joués sous les 27 de chaque saison terminée">Jetons perdus</th>'] + [f'<th data-href="raid/{n}.html">S{n}</th>' for n in season_order]
    avg_vals = [i["avg_rel"] for i in ranking.values()]
    avg_lo, avg_hi = (min(avg_vals), max(avg_vals)) if avg_vals else (0, 0)
    rows = []
    for uid, info in sorted(ranking.items(), key=lambda kv: kv[1]["rank"]):
        cells = [f'<td class="rk">{rosters_mod.table_badge("raid", info, "") or info["rank"]}</td>',
                 f'<td><a class="chip player-btn" href="joueurs/{rosters_mod.player_slug(uid)}.html">{html_escape(names[uid])}</a></td>',
                 f'<td data-score="{uid}">{info["seasons"]}</td>',
                 f'<td{value_to_bg(info["avg_rel"], avg_lo, avg_hi)} data-score="{uid}" title="Moyenne des scores sur {info["seasons"]} saisons">{_fmt_rel(info["avg_rel"] / 100)}</td>',
                 f'<td data-score="{uid}">{sum(seasons[n]["players"][uid]["lost"] or 0 for n in season_order if uid in seasons[n]["players"])}</td>']
        for n in season_order:
            p = seasons[n]["players"].get(uid)
            if p is None:
                cells.append("<td>-</td>")
            else:
                lo, hi = bounds[n]
                cells.append(f'<td{value_to_bg(p["score"], lo, hi)} data-atk="{uid}|{n}|" title="Rang {p["rank"]} sur {seasons[n]["field"]} · {p["n"]} attaques">{_fmt_rel(p["score"])}</td>')
        rows.append(f'<tr{player_row_attrs(uid, "")}>' + "".join(cells) + "</tr>")
    recap = medals_mod.raid_recap(ranking)
    body = (f'<div class="table-scroll"><table class="sortable raid-table" data-atk-base="data/"><thead><tr>{"".join(head)}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>' + RAID_EXPLAIN
            + f'<script type="application/json" id="recap-data">{json.dumps(recap, separators=(",", ":"))}</script>')  # read by raid-attacks.js (the seasons recap dialog)
    html = render_page(nav_active="raid", title="Raid", asset_prefix="", body=body, back_link=guild_crumb(), title_class="hero-title",
                       header_extra="", header_action="", v=ASSETS_VERSION)
    with open(os.path.join(DOCS_DIR, "raid.html"), "w", encoding="utf-8") as f:
        f.write(html)

    # --- one page per season: everybody who played, one column per boss / sub-boss ---------------------------------------
    for n in season_order:
        data = seasons[n]
        keys = data["keys"]
        bb = {k: (lambda v: (min(v), max(v)) if v else (0, 0))([p["by_key"][k][0] for p in data["players"].values() if k in p["by_key"]]) for k in keys}
        s_lo = min((p["score"] for p in data["players"].values()), default=0)
        s_hi = max((p["score"] for p in data["players"].values()), default=0)
        head = ['<th class="rk">#</th>', "<th>Joueur</th>", "<th>Score</th>", '<th title="Jetons non joués sous les 27 de la saison">Jetons perdus</th>']
        for k in keys:
            slot = slots[k]
            label = slot["name"].split(" (")[0]
            head.append(f'<th data-href="../metas/{k}.html#records" title="{html_escape(slot["name"])}"><img class="rb-ico" src="../assets/{slot["art"]}" alt=""><span>{html_escape(label)}</span></th>')
        rows = []
        for uid, p in sorted(data["players"].items(), key=lambda kv: kv[1]["rank"]):
            name = html_escape(names.get(uid, "Ancien membre"))
            who = (f'<a class="chip player-btn" href="../joueurs/{rosters_mod.player_slug(uid)}.html">{name}</a>' if uid in members
                   else f'<span class="chip player-btn ex-pill" title="Ne fait plus partie de la guilde">{name}</span>')
            lost = "–" if p["lost"] is None else p["lost"]  # a season in progress has no lost tokens yet
            raw_note = f' · avant jetons perdus : {_fmt_rel(p["raw"])}' if p["lost"] else ""
            cells = [f'<td class="rk">{p["rank"]}</td>', f"<td>{who}</td>",
                     f'<td{value_to_bg(p["score"], s_lo, s_hi)} data-score="{uid}" title="{p["n"]} attaques · {p["tokens"]} jetons{raw_note}">{_fmt_rel(p["score"])}</td>',
                     f'<td data-score="{uid}" data-sc="lost">{lost}</td>']
            for k in keys:
                v = p["by_key"].get(k)
                if v is None:
                    cells.append("<td>-</td>")
                else:
                    lo, hi = bb[k]
                    cells.append(f'<td{value_to_bg(v[0], lo, hi)} data-atk="{uid}|{n}|{k}" title="{v[1]} attaque{"s" if v[1] > 1 else ""}">{_fmt_rel(v[0])}</td>')
            rows.append(f'<tr{player_row_attrs(uid, "../")}>' + "".join(cells) + "</tr>")
        score_data = {"season": n, "per": medals_mod.TOKENS_PER_SEASON, "field": data["field"], "keys": keys,
                      "p": {uid: {"s": round(p["score"], 6), "r": round(p["raw"], 6), "n": p["n"], "t": p["tokens"], "l": p["lost"], "k": p["rank"],
                                  "b": [[k, round(p["by_key"][k][0], 6), p["by_key"][k][1]] for k in keys if k in p["by_key"]]}
                            for uid, p in data["players"].items()}}
        body = (f'<div class="table-scroll"><table class="sortable raid-table" data-atk-base="../data/"><thead><tr>{"".join(head)}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table></div>' + RAID_EXPLAIN
                + f'<script type="application/json" id="score-data">{json.dumps(score_data, separators=(",", ":"))}</script>')  # read by raid-attacks.js (the score dialog)
        html = render_page(nav_active="raid", nav_sub=f"raid-{n}", title=f"Raid · saison {n}", asset_prefix="../", body=body,
                           back_link=back_link_html("../raid.html", "Raid"), title_class="", header_extra="", header_action="", v=ASSETS_VERSION)
        with open(os.path.join(DOCS_DIR, "raid", f"{n}.html"), "w", encoding="utf-8") as f:
            f.write(html)
    print(f"Generated raid.html + {len(season_order)} season page(s)")


def load_replay_index():
    """docs/data/replays.json: "player|time of the attack" -> id of its replay (scripts/replays.py). Only the main guild has replays."""
    try:
        with open(os.path.join(ROOT, "docs", "data", "replays.json"), encoding="utf-8") as f:
            return json.load(f) if GUILD == "ljp" else {}
    except (OSError, ValueError):
        return {}


def meta_units(slot, rosters):
    """[(meta name, its Core + Flex unit ids)] of a boss / prime, the meta the guild is closest to first (the sheet's order of the Metas page)."""
    return [(name, {uid for role, units in roles if role in ("Core", "Flex") for uid, _ in units}) for _avg, name, roles in rosters_mod.boss_metas(slot, rosters)]


def team_meta(heroes, mow, metas):
    """Name of the meta an attack's team plays, "" when none: the team is made of the meta's Core and Flex units, one unit off at most (a Flex stands in for a Core), and
    when several fit the one the team overlaps most."""
    team = set(heroes) | {mow}
    team.discard(None)
    fits = [(len(team & units), name) for name, units in metas if len(team & units) >= len(team) - 1 and len(team & units) >= 4]
    return max(fits)[1] if fits else ""


def replay_meta_counts(rosters, by_map=False):
    """(boss key, meta name) -> number of replays of raid attacks that ran that meta (team_meta); with by_map the key is (boss key, map board in lower case, meta name):
    the replays of that meta on that map (the Saisons page, one count per map card)."""
    index = load_replay_index()
    if not index:
        return {}
    slots = {sl["key"]: sl for sl in medals_mod.slots()}
    metas = {}
    counts = defaultdict(int)
    for season, entries in medals_mod.season_files().items():
        for e in entries:
            rid = index.get(f'{e.get("userId")}|{e.get("completedOn") or 0}')
            key = medals_mod._medal_key(e)
            if not rid or key not in slots:
                continue
            if key not in metas:
                metas[key] = meta_units(slots[key], rosters)
            name = team_meta([h["unitId"] for h in e.get("heroDetails") or []], (e.get("machineOfWarDetails") or {}).get("unitId"), metas[key])
            if not name:
                continue
            if by_map:
                board = medals_mod.attack_map(season, e)
                if board:
                    counts[(key, board.lower(), name)] += 1
            else:
                counts[(key, name)] += 1
    return dict(counts)


BEST_ATTACKS = 20  # rows of the "Meilleures attaques" table of a Metas page (per map when a map is chosen)


def best_attacks_html(key, attacks, names, members, unit_names, prefix, metas=()):
    """Best attacks (relative damage, best first) on a boss or prime over the stored seasons, L4 / L5 / M1-M3 only, by the current members: player, season and
    boss level, map, team, damage, type, relative damage. Finishing blows have no relative figure and are left out. The map thumbnails above the table filter it
    (raid-attacks.js): with no map chosen the BEST_ATTACKS best attacks show, with one chosen its own best ones (the other rows are hidden)."""
    rows = [(a["rel"], season, a) for season, atks in attacks.items() for a in atks if a["key"] == key and a["rel"] is not None and a["uid"] in members]
    rows.sort(key=lambda r: -r[0])
    if not rows:
        return ""
    # the table shows the BEST_ATTACKS best attacks of what is chosen: a map, a level and a meta, any of the three or none (the filters above it). Every row lists the lists it is in
    # (data-t, space-separated "<map>/<level>/<meta>/<R or empty>", "" for a filter left open, spaces of a meta name as "_"); raid-attacks.js shows the rows of the chosen list
    def slug(x):
        return (x or "").replace(" ", "_")

    replays = load_replay_index()
    for r in rows:
        r[2]["_meta"] = team_meta(r[2]["heroes"], r[2]["mow"], metas)
        r[2]["_rid"] = replays.get(f'{r[2]["uid"]}|{r[2]["at"]}')  # a replay of this attack: a play mark before the damage, a link to replay.html
    lists = defaultdict(list)
    for r in rows:
        a = r[2]
        for m in {"", (a["map"] or "").lower()}:
            for l in {"", a["lvl"]}:
                for t in {"", slug(a["_meta"])}:
                    for rf in {"", "R" if a["_rid"] else ""}:  # "R": the "Replays uniquement" toggle, only the attacks that have a replay
                        lists[f"{m}/{l}/{t}/{rf}"].append(r)
    member_of = defaultdict(list)
    for name, lst in lists.items():
        for r in lst[:BEST_ATTACKS]:
            member_of[id(r[2])].append(name)
    per_map = {a["map"] for _, _, a in rows if a["map"]}
    rows = [r for r in rows if id(r[2]) in member_of]
    lo, hi = rows[min(len(rows), BEST_ATTACKS) - 1][0], rows[0][0]

    def unit(uid, cls=""):
        return f'<img class="atk-u{cls}" src="{prefix}assets/units/{uid}.webp" alt="" title="{html_escape(unit_names.get(uid, uid))}" loading="lazy">'

    def map_thumb(board, cls="atk-map"):
        return f'<img class="{cls}" src="{prefix}assets/raid-maps/{board.lower()}.webp" alt="" title="{html_escape(medals_mod.map_label(board))}" loading="lazy">'

    body = ""
    for rel, season, a in rows:
        rid = a["_rid"]  # the play mark links to replay.html (the cell still opens the season's attacks elsewhere)
        play = f'<a class="atk-playlink" href="{prefix}r/{rid}.html" title="Voir le replay"><span class="atk-playmark" aria-label="Replay disponible">▶</span></a>' if rid else ""
        team = "".join(unit(h) for h in a["heroes"]) + (unit(a["mow"], " atk-mow") if a["mow"] else "")
        kind_cls = " atk-os" if a["kind"] == "OS" else ""
        dmg = f"{a['dmg']:,}".replace(",", "\u202f")  # thin spaces between the thousands
        who = f'<a class="chip player-btn" href="{prefix}joueurs/{rosters_mod.player_slug(a["uid"])}.html">{html_escape(names[a["uid"]])}</a>'
        board = a["map"]
        atk = f' data-atk="{a["uid"]}|{season}|{key}"'  # every cell but Joueur and Saison opens the attacks dialog
        # the row opens the player (row-link.js, linkify_rows); the season cell opens that season, like a season column does in the other tables
        body += (f'<tr{player_row_attrs(a["uid"], prefix)} data-map="{board.lower() if board else ""}" data-lvl="{a["lvl"]}" data-t="{" ".join(member_of[id(a)])}"{"" if "///" in member_of[id(a)] else " hidden"}>'
                 f'<td>{who}</td>'
                 f'<td class="alt-link" data-sort="{season}.{["L4", "L5", "M1", "M2", "M3"].index(a["lvl"]) + 1}"><a class="cl" href="{prefix}raid/{season}.html">S{season} · {a["lvl"]}</a></td>'
                 f'<td data-sort="{board or ""}"{atk}>{map_thumb(board) if board else "—"}</td><td{atk}><div class="atk-team">{team}</div></td>'
                 f'<td data-sort="{a["dmg"]}"{atk}>{play}{dmg}</td><td{atk}><span class="atk-kind{kind_cls}">{a["kind"]}</span></td>'
                 f'<td{value_to_bg(rel, lo, hi)} data-sort="{rel:.4f}"{atk}>{_fmt_rel(rel)}</td></tr>')
    head = "".join(f"<th>{h}</th>" for h in ("Joueur", "Saison", "Map", "Compo", "Dégâts", "Type", "Relatif"))
    chips = ""
    if per_map:  # the maps this boss was played on, latest season first
        used = {}
        for season, atks in sorted(attacks.items(), reverse=True):
            for a in atks:
                if a["key"] == key and a["map"]:
                    used.setdefault(a["map"], []).append(season)
        chips = ('<div class="map-filter" role="group" aria-label="Filtrer par map"><button type="button" class="map-chip" data-map="" aria-pressed="true"><span>Toutes</span></button>'
                 + "".join(f'<button type="button" class="map-chip" data-map="{b.lower()}" aria-pressed="false" title="{html_escape(medals_mod.map_label(b))} · {", ".join("S" + str(x) for x in sorted(set(ss), reverse=True))}">'
                           f'{map_thumb(b, "map-chip-img")}</button>' for b, ss in used.items()) + "</div>")
    levels = [lv for lv in ("L4", "L5", "M1", "M2", "M3") if lists.get("/" + lv + "//")]
    lvl_chips = ""
    if len(levels) > 1:  # the levels these attacks were played at, under the maps
        lvl_chips = ('<div class="lvl-filter" role="group" aria-label="Filtrer par niveau"><button type="button" class="lvl-chip" data-lvl="" aria-pressed="true">Tous</button>'
                     + "".join(f'<button type="button" class="lvl-chip" data-lvl="{lv}" aria-pressed="false">{lv}</button>' for lv in levels) + "</div>")
    used_metas = [name for name, _ in metas if lists.get("//" + slug(name) + "/")]
    meta_chips = ""
    if len(used_metas) > 1:  # the metas these attacks played, under the levels
        meta_chips = ('<div class="lvl-filter meta-filter" role="group" aria-label="Filtrer par méta"><button type="button" class="lvl-chip meta-chip" data-meta="" aria-pressed="true">Toutes</button>'
                      + "".join(f'<button type="button" class="lvl-chip meta-chip" data-meta="{html_escape(slug(n))}" aria-pressed="false">{rosters_mod._meta_icon(n, prefix).replace("meta-ico", "meta-ico mc-ico")}{html_escape(n)}</button>' for n in used_metas) + "</div>")
    rep_toggle = ""
    if lists.get("///R"):  # at least one attack of this boss has a replay
        rep_toggle = ('<div class="lvl-filter rep-filter"><button type="button" class="lvl-chip rep-toggle" aria-pressed="false" title="Ne garder que les attaques dont le replay est disponible">'
                      f'<span class="atk-playmark" aria-hidden="true">▶</span> Replays uniquement <small>({sum(1 for r in lists["///R"])})</small></button></div>')
    return (f'<h2>Meilleures attaques</h2>{chips}{lvl_chips}{meta_chips}{rep_toggle}<div class="table-scroll"><table class="sortable raid-table atk-top" data-atk-base="{prefix}data/"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')


def boss_records(all_wars, rosters):
    """The records of the members (their all-time relative damage against each boss / prime, season by season): what the Records page used to hold, now shown in the cards of the
    Metas page (podium of three) and in the page of each boss (the full table, under the best attacks). None when there is no raid history."""
    if not rosters or not medals_mod.season_files():
        return None
    members = {r["uid"]: r for r in rosters}
    names = raid_names(all_wars, rosters)
    seasons = medals_mod.raid_seasons()
    relative = medals_mod.boss_relative(set(members))
    podium = {}
    for slot in medals_mod.slots():
        field = sorted(relative.get(slot["key"], {}).items(), key=lambda kv: -kv[1][0])[:3]
        podium[slot["key"]] = [(names[u], _fmt_rel(v[0])) for u, v in field]
    return {"members": members, "names": names, "seasons": seasons, "relative": relative, "podium": podium}


def records_table_html(slot, rec):
    """The members ranked on their all-time relative damage against this boss, one column per season it was fought (the old Records page of the boss), for a Metas boss page (prefix "../")."""
    key, members, names, seasons, relative = slot["key"], rec["members"], rec["names"], rec["seasons"], rec["relative"]
    played = sorted((n for n, d in seasons.items() if key in d["keys"]), reverse=True)
    field = sorted(relative.get(key, {}).items(), key=lambda kv: -kv[1][0])
    bounds = {}
    for n in played:
        vals = [seasons[n]["players"][u]["by_key"][key][0] for u in members if u in seasons[n]["players"] and key in seasons[n]["players"][u]["by_key"]]
        bounds[n] = (min(vals), max(vals)) if vals else (0, 0)
    head = ['<th class="rk">#</th>', "<th>Joueur</th>", "<th>Relatif</th>", "<th>Attaques</th>"] + [f'<th data-href="../raid/{n}.html">S{n}</th>' for n in played]
    values = [v[0] for _, v in field]
    lo, hi = (min(values), max(values)) if values else (0, 0)
    rows = []
    for uid, (rel, n_att) in field:
        rank = 1 + sum(1 for _, v in field if v[0] > rel)
        cells = [f'<td class="rk">{rank}</td>',
                 f'<td><a class="chip player-btn" href="../joueurs/{rosters_mod.player_slug(uid)}.html">{html_escape(names[uid])}</a></td>',
                 f'<td{value_to_bg(rel, lo, hi)}>{_fmt_rel(rel)}</td>', f"<td>{n_att}</td>"]
        for n in played:
            v = seasons[n]["players"].get(uid, {}).get("by_key", {}).get(key)
            if v is None:
                cells.append("<td>-</td>")
            else:
                blo, bhi = bounds[n]
                cells.append(f'<td{value_to_bg(v[0], blo, bhi)} data-atk="{uid}|{n}|{key}" title="{v[1]} attaque{"s" if v[1] > 1 else ""}">{_fmt_rel(v[0])}</td>')
        rows.append(f'<tr{player_row_attrs(uid, "../")}>' + "".join(cells) + "</tr>")
    table = (f'<div class="table-scroll"><table class="sortable raid-table" data-atk-base="../data/"><thead><tr>{"".join(head)}</tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table></div>') if rows else '<p class="raid-explain">Aucun membre n\'a encore attaqué ce boss.</p>'
    return f'<h2 id="records">Records</h2>{table}'


def render_metas_page(all_wars):
    """docs/metas.html (one small card per boss / prime: its metas, then the podium of the records) and docs/metas/<key>.html (the detail of those metas, then the best
    attacks on that boss, then the records of the members: the table the Records page used to hold). There is no Records page any more."""
    rosters = rosters_mod.load_rosters()
    if not rosters:
        return
    os.makedirs(os.path.join(DOCS_DIR, "metas"), exist_ok=True)
    rec = boss_records(all_wars, rosters)
    index_body = rosters_mod.render_metas_index_body(rosters, replay_meta_counts(rosters), rec["podium"] if rec else None) + (BOSS_EXPLAIN if rec else "")
    html = render_page(nav_active="metas", page_kind="boss", title="Métas", asset_prefix="", body=index_body,
                       back_link=raid_back(), title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION)
    with open(os.path.join(DOCS_DIR, "metas.html"), "w", encoding="utf-8") as f:
        f.write(html)
    attacks = medals_mod.season_attacks()
    names = raid_names(all_wars, rosters)
    members = {r["uid"] for r in rosters}
    unit_names = rosters_mod._unit_names()
    slots = medals_mod.slots()
    for slot in slots:
        body = (rosters_mod.render_boss_metas_body(slot, rosters) + best_attacks_html(slot["key"], attacks, names, members, unit_names, "../", meta_units(slot, rosters))
                + (records_table_html(slot, rec) if rec else ""))
        html = render_page(nav_active="metas", page_kind="boss", title=slot["name"], asset_prefix="../", body=body,
                           back_link=back_link_html("../metas.html", "Métas"), title_class="", header_extra="", header_action="", v=ASSETS_VERSION,
                           title_icon=f'<img class="title-ico" src="../assets/{slot["art"]}" alt="">')
        with open(os.path.join(DOCS_DIR, "metas", f"{slot['key']}.html"), "w", encoding="utf-8") as f:
            f.write(html)
    # the Records page and its boss pages are gone: remove what an older run left
    old = os.path.join(DOCS_DIR, "records.html")
    if os.path.exists(old):
        os.remove(old)
    shutil.rmtree(os.path.join(DOCS_DIR, "records"), ignore_errors=True)
    print(f"Generated metas.html + {len(slots)} boss page(s)")


RAID_SIMULATION = False  # the Raid > Simulation page (raid-simulation.html, assets/raid-simulation.js) is hidden for now: no menu entry, no page published; set True to bring it back


def render_raid_simulation_page(all_wars):
    """docs/raid-simulation.html (first item of the Raid menu, before the seasons): pick a boss (or prime), the map it is played on, and the level, and get the recommended meta
    of that boss, with a link to its page (best attacks of that map and level, records). Everything is in the page (raid-simulation.js): the recommended metas of every boss are
    embedded, only the one of the chosen boss is shown."""
    if GUILD != "ljp":
        return
    if not RAID_SIMULATION:  # hidden: the page is not generated (and an old copy is taken off the site)
        old = os.path.join(DOCS_DIR, "raid-simulation.html")
        if os.path.exists(old):
            os.remove(old)
        return
    rosters = rosters_mod.load_rosters()
    if not rosters:
        return
    slots = medals_mod.slots()
    used = {}  # boss key -> the boards it was played on, latest season first
    for season, atks in sorted(medals_mod.season_attacks().items(), reverse=True):
        for a in atks:
            if a["map"] and a["map"] not in used.setdefault(a["key"], []):
                used[a["key"]].append(a["map"])
    unit_names = rosters_mod._unit_names()
    names = {r["uid"]: r["name"] for r in rosters}
    replays = load_replay_index()
    attacks = medals_mod.season_attacks()
    chip = lambda cls, attrs, art, label, ratio="": (f'<button type="button" class="map-chip sim-map-chip {cls}" {attrs} aria-pressed="false" title="{label}">'  # the map chips of the war page's steps
                                                      f'<span class="sim-map-art{ratio}"><img class="map-chip-img" src="{art}" alt="" loading="lazy"></span><span>{label}</span></button>')
    bosses, primes, maps, tables = "", "", "", ""
    for slot in slots:
        key = slot["key"]
        label = html_escape(slot["name"])
        c = (f'<button type="button" class="rs-boss" data-boss="{key}" aria-pressed="false" title="{label}"><img src="assets/{slot["art"]}" alt=""><span>{label}</span></button>')  # small pills: a boss is one line of text
        if " (" in slot["name"]:
            primes += c
        else:
            bosses += c
        chips = "".join(chip("rs-map", f'data-map="{b.lower()}"', f'assets/raid-maps/{b.lower()}.webp', html_escape(medals_mod.map_label(b)), " rs-portrait") for b in used.get(key, []))
        maps += f'<div class="sim-maps rs-maps" data-for="{key}" hidden>{chips or "<p class=mnone>Pas encore jouée sur une map connue</p>"}</div>'
        for board in used.get(key, []):  # the attacks we have on that boss and map: the level, the damage, who dealt it and, when the game's replay was kept, the way to play it again
            found = sorted((a for atks in attacks.values() for a in atks if a["key"] == key and a["map"] == board and a["uid"] in names), key=lambda a: -a["dmg"])[:30]
            rows = ""
            for a in found:
                rid = replays.get(f'{a["uid"]}|{a["at"]}')
                heroes = ",".join(u for u in a["heroes"] if os.path.exists(os.path.join(ASSETS_DIR, "units", u + ".webp")))  # the avatars are drawn by the page when the table shows (a light page)
                mow = a["mow"] if a["mow"] and os.path.exists(os.path.join(ASSETS_DIR, "units", a["mow"] + ".webp")) else ""
                dmg = f"{a['dmg']:,}".replace(",", "\u202f")
                rows += (f'<tr tabindex="0" data-lvl="{a["lvl"]}" data-dmg="{dmg}" data-who="{html_escape(names[a["uid"]])}"' + (f' data-rid="{rid}"' if rid else "") + f'><td class="a-lvl"><b>{a["lvl"]}</b></td>'
                         f'<td class="a-who"><b>{html_escape(names[a["uid"]])}</b></td><td class="a-dmg">{dmg}</td><td class="a-comp" data-team="{heroes}" data-mow="{mow}"></td><td class="a-rp">{"<span class=atk-playmark title=Replay>▶</span>" if rid else ""}</td></tr>')
            tables += (f'<div class="rs-tbl" data-for="{key}" data-map="{board.lower()}" hidden>' + (f'<table class="attacks-table sim-table"><thead><tr><th class="a-lvl">Niveau</th><th class="a-who">Joueur</th><th class="a-dmg">Dégâts</th><th class="a-comp">Équipe</th><th class="a-rp"></th></tr></thead><tbody>{rows}</tbody></table>'
                       if rows else '<p class="mnone">Aucune attaque connue sur cette map.</p>') + "</div>")
    body = (
        '<div id="rsim" class="sim">'
        f'<section class="sim-step" id="rs-s-boss"><h2><span class="sim-n">1</span>Boss</h2><div class="rs-row rs-line">{bosses}</div><div class="rs-row rs-line">{primes}</div></section>'
        f'<section class="sim-step" id="rs-s-map" hidden><h2><span class="sim-n">2</span>Map</h2>{maps}</section>'
        '<section class="sim-step" id="rs-s-team" hidden><h2><span class="sim-n">3</span>Équipe</h2>'
        '<div class="sim-modes" role="group" aria-label="Mode">'
        '<button type="button" class="map-chip sim-mode-btn" data-mode="rec" aria-pressed="true"><b>Conseillée</b><small>nos attaques déjà jouées sur cette map</small></button>'
        '<button type="button" class="map-chip sim-mode-btn" data-mode="custom" aria-pressed="false" title="Choisir la difficulté, ses 5 personnages et sa machine dans son roster"><b>Personnalisée</b><small>mon roster</small></button></div>'
        f'<div class="sim-atk-grid"><div class="sim-list"><div id="rs-rec">{tables}</div><div id="rs-custom" hidden></div></div><aside class="sim-preview" aria-label="Aperçu de la map"></aside></div></section></div>'
        f'<script src="assets/roster-picker.js?v={ASSETS_VERSION}"></script><script src="assets/raid-simulation.js?v={ASSETS_VERSION}"></script>'
    )
    html = render_page(nav_active="rsim", page_kind="boss", title="Simulation", asset_prefix="", body=body, back_link=back_link_html("raid.html", "Raid"),
                       title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION)
    with open(os.path.join(DOCS_DIR, "raid-simulation.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Generated raid-simulation.html ({len(slots)} bosses)")


BOARD_BOSS = {"magnus": "Magnus", "lion": "Lion", "sk": "SilentKing", "mortarion": "Mortarion", "dakka": "Ghazghkull", "belisarius": "BelisariusRW", "riptide": "Riptide", "khaine": "AvatarOfKhaine", "screamer": "ScreamerKiller"}  # board name -> boss slot key
NEXT_STAGES = ("M3", "M2", "M1", "L5", "L4")  # the order of the page: the hardest boss first


def render_next_season_page():
    """docs/saison-prochaine.html: the season in progress (the title, "Saison 114") and the next one ("Saison 115"), each reached from a chip of the other's list ("Saison prochaine" last, "Saison en cours" first).
    Each view shows the five bosses of that raid season (data/raid_maps.json), each with its two primes' maps around the boss's bigger map, the metas of each (and their units)
    at the bottom of its card, then the members' completion of the boss's best meta (and of its primes') under the maps, best first.
    Chips (the boss's map with its logo in the middle): anchors stacked at the left and sticky on big screens (they scroll to each boss), a radio-like filter on small and medium ones (saison-prochaine.js)."""
    rosters = rosters_mod.load_rosters()
    if not rosters or not medals_mod.RAID_MAPS:
        return
    played = max(medals_mod.season_files()) if medals_mod.season_files() else max(medals_mod.RAID_MAPS) - 1  # the latest season with attacks = the one in progress (even before anyone has hit a boss at Legendary 4: its first attacks are not "valid" ones yet)
    known = sorted(medals_mod.RAID_MAPS)
    current = max((n for n in known if n <= played), default=known[0])
    upcoming = min((n for n in known if n > current), default=None)
    slots = medals_mod.slots()
    by_key = {sl["key"]: i for i, sl in enumerate(slots)}
    owned = {r["uid"]: {u["id"]: u for u in r["units"]} for r in rosters}
    unit_names = rosters_mod._unit_names()
    replays_on = replay_meta_counts(rosters, by_map=True)  # (boss, map, meta) -> replays available

    def primes_of(boss_key):
        i, out = by_key[boss_key] + 1, []
        while i < len(slots) and " (" in slots[i]["name"]:
            out.append(slots[i])
            i += 1
        return out

    def metas_html(slot, board):
        rows = ""
        for _avg, team, roles in rosters_mod.boss_metas(slot, rosters):
            units = ""
            for ri, (_role, entries) in enumerate(roles):
                imgs = "".join(
                    f'<img class="ns-unit" src="assets/units/{uid}.webp" alt="" title="{html_escape(unit_names.get(uid, uid))}" loading="lazy">'
                    for uid, _req in entries if os.path.exists(os.path.join(ASSETS_DIR, "units", uid + ".webp")))
                units += f'<span class="ns-role{" ns-role-next" if ri else ""}">{imgs}</span>'
            n = replays_on.get((slot["key"], board.lower(), team), 0)  # the replays of this meta on this very map
            play = f'<span class="ns-rep" title="{n} replay{"s" if n > 1 else ""} de cette méta sur cette map">▶ {n}</span>' if n else ""
            rows += (f'<div class="ns-meta-row"><a class="ns-meta" href="metas/{slot["key"]}.html">{rosters_mod._meta_icon(team, "")}<span>{html_escape(team)}</span>{play}</a>'
                     f'<span class="ns-units">{units}</span></div>')
        return f'<div class="ns-metas">{rows or "<span class=ns-nometa>Pas de méta</span>"}</div>'

    def card(slot, board, cls, label):
        return (f'<article class="ns-card {cls}"><div class="ns-map"><img class="ns-map-img" src="assets/raid-maps/{board.lower()}.webp" alt="{html_escape(medals_mod.map_label(board))}" loading="lazy">'
                f'<img class="ns-logo" src="assets/{slot["art"]}" alt=""></div>'
                f'<div class="ns-name"><b>{html_escape(slot["name"].split(" (")[0])}</b><small>{html_escape(label)} · {html_escape(medals_mod.map_label(board))}</small></div>{metas_html(slot, board)}</article>')

    def players_list(slot):
        """The members, best completion of this boss's / prime's metas first: one line each (rank, name, %)."""
        scored = sorted(((rosters_mod.boss_completion(owned[r["uid"]], slot["key"])[0] or 0, r) for r in rosters), key=lambda x: (-x[0], x[1]["name"].casefold()))
        rows = ""
        for i, (v, r) in enumerate(scored, 1):
            slug, pct = rosters_mod.player_slug(r["uid"]), round(v * 100)
            rows += (f'<li><a class="ns-row" href="joueurs/{slug}.html"><span class="ns-rk">{i}</span><span class="ns-who">{html_escape(r["name"])}</span>'
                     f'<span class="pg-v {rosters_mod._pct_class(pct)}">{pct}%</span></a></li>')
        return f'<ul class="ns-list">{rows}</ul>'

    def view(season, vid, title, hidden, other=None):
        """other: (the view to switch to, its label): a chip of the list, last in the season in progress's, first in the next season's."""
        stages = medals_mod.RAID_MAPS[season]
        sections, chips = "", ""  # the chips are anchors to the boss sections
        for stage in NEXT_STAGES:
            triple = stages.get(stage)
            if not triple:
                continue
            prefix_name = triple[1].split("_")[1].lower()
            boss_key = BOARD_BOSS.get(prefix_name) or next((sl["key"] for sl in slots if " (" not in sl["name"] and sl["key"].lower().startswith(prefix_name)), None)
            if boss_key not in by_key:
                continue
            boss, primes = slots[by_key[boss_key]], primes_of(boss_key)
            prime_a = primes[0] if primes else boss
            prime_b = primes[1] if len(primes) > 1 else prime_a
            chips += (f'<a class="map-chip ns-chip" data-boss="{boss_key}" href="#boss-{vid}-{boss_key}" title="{html_escape(boss["name"])} · {stage}">'
                      f'<span class="ns-chip-map"><img class="map-chip-img" src="assets/raid-maps/{triple[1].lower()}.webp" alt="" loading="lazy">'
                      f'<img class="ns-chip-logo" src="assets/{boss["art"]}" alt=""></span><span class="ns-chip-stage">{stage}</span></a>')
            cards = card(prime_a, triple[0], "ns-prime ns-p1", "Prime") + card(boss, triple[1], "ns-main", f"Boss {stage}") + card(prime_b, triple[2], "ns-prime ns-p2", "Prime")
            lists = players_list(prime_a) + players_list(boss) + players_list(prime_b)
            sections += (f'<section class="ns-boss" id="boss-{vid}-{boss_key}" data-boss="{boss_key}"><h2 class="ns-title"><img src="assets/{boss["art"]}" alt="">{html_escape(boss["name"])}<small>{stage}</small></h2>'
                         f'<div class="ns-maps">{cards}{lists}</div></section>')
        if other:
            arrow = ('<svg class="arrow" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
                     + ('<path d="M5 12h14M12 5l7 7-7 7"/>' if vid == "cur" else '<path d="M19 12H5M12 5l-7 7 7 7"/>') + '</svg>')
            go = (f'<a class="map-chip ns-season" data-go="{other[0]}" href="saison-prochaine.html{"#prochaine" if other[0] == "next" else ""}">'
                  f'<span class="ns-chip-map ns-season-map">{arrow}</span><span class="ns-chip-stage">{other[1]}</span></a>')
            chips = go + chips if vid == "next" else chips + go
        return (f'<div class="ns-view" id="ns-{vid}" data-view="{vid}" data-title="{html_escape(title)}" data-season="{season}"{" hidden" if hidden else ""}>'
                f'<nav class="map-filter ns-filter" aria-label="Aller à un boss">{chips}</nav>{sections}</div>')

    body = view(current, "cur", f"Saison {current}", False, ("next", "Saison prochaine") if upcoming is not None else None)
    action = ""
    if upcoming is not None:
        body += view(upcoming, "next", f"Saison {upcoming}", True, ("cur", "Saison en cours"))
    body += f'<script src="assets/saison-prochaine.js?v={ASSETS_VERSION}"></script>'
    html = render_page(nav_active="next", page_kind="boss", title=f"Saison {current}", asset_prefix="", body=body,
                       back_link=raid_back(), title_class="hero-title", header_extra="", header_action=action, v=ASSETS_VERSION)
    with open(os.path.join(DOCS_DIR, "saison-prochaine.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Generated saison-prochaine.html (season {current} in progress" + (f", {upcoming} next)" if upcoming is not None else ")"))


def render_profile_page():
    """docs/profil.html: "Qui êtes-vous ?", the list of the members that have a page; picking one stores it in the browser (profile.js)."""
    rosters = rosters_mod.load_rosters()
    if not rosters:
        return
    picks = "".join(
        f'<button type="button" class="who-pick" data-slug="{rosters_mod.player_slug(r["uid"])}" data-name="{html_escape(r["name"]).replace(chr(34), "&quot;")}">{html_escape(r["name"])}</button>'
        for r in sorted(rosters, key=lambda r: r["name"].casefold())
    )
    body = f'<div class="who-list" id="who-list">{picks}</div>'
    html = render_page(
        nav_active="profile", title="Qui êtes-vous ?", asset_prefix="", body=body, back_link=guild_crumb(), title_class="hero-title",
        header_extra="", header_action="", v=ASSETS_VERSION,
    )
    with open(os.path.join(DOCS_DIR, "profil.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print("Generated profil.html")


def render_replay_page():
    """docs/replay.html: the shell of the replay player (replay.html#<id>, see replay.js); the replays themselves are docs/data/replays/<id>.json (scripts/replays.py)."""
    names = {r["uid"]: r["name"] for r in rosters_mod.load_rosters()}
    body = ('<div class="rp" id="rp"><p class="mnone">Chargement du replay…</p></div>'
            f'<script type="application/json" id="rp-names">{json.dumps(names, ensure_ascii=False).replace("<", chr(92) + "u003c")}</script>'
            f'<script src="assets/replay.js?v={ASSETS_VERSION}"></script>')
    html = render_page(nav_active="raid", page_kind="replay", title="Replay", asset_prefix="", body=body, back_link=back_link_html("raid.html", "Raid"),
                       title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION)
    with open(os.path.join(DOCS_DIR, "replay.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print("Generated replay.html")


SITE_URL = "https://alvajp.github.io/gw/"  # the published site: a link preview (Open Graph) needs absolute addresses


def render_replay_pages():
    """docs/r/<id>.html, one page per replay (scripts/replays.py): the same player as replay.html, but at an address of its own, with <meta> tags (Open Graph / Twitter) that make
    Discord & co preview the link: the picture of the run (docs/assets/replay-cards/<id>.jpg, scripts/replay_cards.py) and a line saying who, the damage, the season and the level.
    The pages of the shared links (a chat does not run the page, so a #fragment could not name the replay)."""
    if GUILD != "ljp":
        return
    import replay_cards
    names = {r["uid"]: r["name"] for r in rosters_mod.load_rosters()}
    bosses = {sl["key"]: sl["name"] for sl in medals_mod.slots()}
    os.makedirs(os.path.join(DOCS_DIR, "r"), exist_ok=True)
    names_json = json.dumps(names, ensure_ascii=False).replace("<", chr(92) + "u003c")
    n = 0
    for path in sorted(glob.glob(os.path.join(DOCS_DIR, "data", "replays", "*.json"))):
        rid = os.path.basename(path)[:-5]
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        title, desc, _lines = replay_cards.summary(d, names.get(d.get("user"), "Joueur"), bosses.get(d.get("key"), "Raid"), medals_mod.map_label(d.get("map")))
        url, img = f"{SITE_URL}r/{rid}.html", f"{SITE_URL}assets/replay-cards/{rid}.jpg"
        has_img = os.path.exists(os.path.join(DOCS_DIR, "assets", "replay-cards", rid + ".jpg"))
        if not has_img:
            print(f"  ATTENTION : pas de carte d'aperçu pour le replay {rid} (python3 scripts/replay_cards.py {rid})")
        meta = [("og:type", "website"), ("og:site_name", "Les Joyeux Psychos"), ("og:title", title), ("og:description", desc), ("og:url", url)]
        if has_img:
            meta += [("og:image", img), ("og:image:width", "1200"), ("og:image:height", "630")]
        tags = "".join(f'<meta property="{k}" content="{html_escape(v)}">\n' for k, v in meta)
        tags += f'<meta name="twitter:card" content="{"summary_large_image" if has_img else "summary"}">\n<meta name="description" content="{html_escape(desc)}">\n<meta name="theme-color" content="#f2b134">\n'
        body = ('<div class="rp" id="rp" data-base="../"><p class="mnone">Chargement du replay…</p></div>'
                f'<script type="application/json" id="rp-names">{names_json}</script>'
                f'<script src="../assets/replay.js?v={ASSETS_VERSION}"></script>')
        html = render_page(nav_active="raid", page_kind="replay", title=html_escape(title), asset_prefix="../", body=body, back_link=back_link_html("../raid.html", "Raid"),
                           title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION, head_extra=tags)
        with open(os.path.join(DOCS_DIR, "r", rid + ".html"), "w", encoding="utf-8") as f:
            f.write(html)
        n += 1
    print(f"Generated {n} replay page(s) (r/<id>.html)")


def render_players_pages(war_rank=None, raid_rank=None, medals=None, badges=None, recaps=None, war_metas=None):
    """docs/joueurs.html (member list) + docs/joueurs/<id>.html (one roster each),
    from the API payloads in data/rosters/ (see fetch_rosters.py). Skipped when there are none."""
    rosters = rosters_mod.load_rosters()
    if not rosters:
        return
    os.makedirs(os.path.join(DOCS_DIR, "joueurs"), exist_ok=True)
    roles = medals_mod.guild_roles()
    html = render_page(
        nav_active="players", title="Joueurs", asset_prefix="", body=rosters_mod.render_players_index_body(rosters, war=war_rank, raid=raid_rank, medals=medals),
        back_link=guild_crumb(), title_class="hero-title", header_extra="", header_action="", v=ASSETS_VERSION,
    )
    with open(os.path.join(DOCS_DIR, "joueurs.html"), "w", encoding="utf-8") as f:
        f.write(html)
    rosters_mod.write_boss_modals(rosters, DOCS_DIR)
    for r in rosters:
        html = render_page(
            nav_active="players", title=r["name"], asset_prefix="../", body=rosters_mod.render_player_body(r, "../", war_recap=recaps, war_metas=war_metas, war=(war_rank or {}).get(r["uid"]), medals=(medals or {}).get(r["uid"]),
                                                raid=(raid_rank or {}).get(r["uid"]), raid_known=bool(raid_rank), badges=(badges or {}).get(r["uid"], ())),
            back_link=back_link_html("../joueurs.html", "Joueurs"), title_class="", header_extra="", title_icon=rosters_mod.avatar_html(r["uid"], "../", "title-av"),
            header_action=(f'<span class="role-inline">· {roles[r["uid"]]}</span>' if r["uid"] in roles else ""), v=ASSETS_VERSION,
            bg=player_background((war_rank or {}).get(r["uid"]), (raid_rank or {}).get(r["uid"])),
        )
        with open(os.path.join(DOCS_DIR, "joueurs", rosters_mod.player_slug(r["uid"]) + ".html"), "w", encoding="utf-8") as f:
            f.write(html)
    print(f"Generated {len(rosters)} player page(s) + joueurs.html")


def load_wars():
    """Every captured and legacy war with its computed ranking, in chronological order."""
    all_wars = []
    for slug, json_path, maps, extra in discover_wars():
        result = compute_ranking(json_path, maps, extra)
        result["boards"] = war_boards(maps)
        result["layouts"] = war_layouts(maps)
        season = int(maps.get("season") or 0)
        war_number = int(maps.get("war_number") or 0)
        outcome = maps.get("result")
        all_wars.append({"slug": slug, "result": result, "season": season, "war_number": war_number, "outcome": outcome})

    for slug, legacy_path in discover_legacy_wars():
        legacy_data = load_legacy(legacy_path)
        result = compute_legacy_ranking(legacy_path)
        season = int(legacy_data.get("season") or 0)
        war_number = int(legacy_data.get("war_number") or 0)
        result["war_start"] = war_number  # no timestamp available; order within season by war_number
        outcome = legacy_data.get("result")
        all_wars.append({"slug": slug, "result": result, "season": season, "war_number": war_number, "outcome": outcome})

    all_wars.sort(key=lambda w: (w["season"], w["result"]["war_start"]))
    return all_wars


def relocate_assets():
    """The guild's pages live one folder deeper than the shared docs/assets: every `assets/` reference (links, images, scripts, data attributes)
    gets one more `../` (the pages were generated as if they sat at the root, with their own depth in the prefix)."""
    pat = re.compile(r"(?<![\w./-])((?:\.\./)*)assets/")
    for folder, _dirs, names in os.walk(DOCS_DIR):
        for name in names:
            if not name.endswith(".html"):
                continue
            path = os.path.join(folder, name)
            with open(path, encoding="utf-8") as f:
                html = f.read()
            with open(path, "w", encoding="utf-8") as f:
                f.write(pat.sub(lambda m: "../" + m.group(1) + "assets/", html))


def main_roster_only():
    """The second guild (GUILD=cabale): no war captures and no raid history (that needs the guild's own key), so only what the members' API keys give:
    the Joueurs pages, the Métas, the Saison prochaine page and "Qui êtes-vous ?". Written to docs/<guild>/, which is rebuilt from scratch each time."""
    shutil.rmtree(DOCS_DIR, ignore_errors=True)
    os.makedirs(DOCS_DIR)
    rosters = rosters_mod.load_rosters()
    PLAYER_SLUGS.update({r["uid"]: rosters_mod.player_slug(r["uid"]) for r in rosters})
    rosters_mod.apply_default_relics()
    NAV_SEASONS["raid"] = []
    render_home([], {})
    render_players_pages()
    render_profile_page()
    render_next_season_page()
    render_metas_page([])
    relocate_assets()
    print(f"Generated the {GUILD} site ({len(rosters)} member(s)) into {DOCS_DIR}")


def main():
    if GUILD != "ljp":
        return main_roster_only()
    os.makedirs(os.path.join(DOCS_DIR, "wars"), exist_ok=True)
    os.makedirs(os.path.join(DOCS_DIR, "seasons"), exist_ok=True)

    all_wars = load_wars()
    PLAYER_SLUGS.update({r["uid"]: rosters_mod.player_slug(r["uid"]) for r in rosters_mod.load_rosters()})
    rosters_mod.apply_default_relics()

    active_uids = frozenset()
    if all_wars:
        last_war = all_wars[-1]
        our_idx = find_team_idx(last_war["result"]["guilds"], OUR_GUILD)
        active_uids = frozenset(
            uid for uid, ps in last_war["result"]["player_stats"].items() if ps["team"] == our_idx
        )

    seasons = defaultdict(list)
    for w in all_wars:
        seasons[w["season"]].append(w)
    NAV_SEASONS["war"] = sorted(seasons, reverse=True)
    for season_n, season_wars in seasons.items():  # the third menu row: this season's wars, in the order they were fought, the opponent with a win / loss dot
        NAV_WARS[season_n] = []
        for w in sorted(season_wars, key=lambda w: w["result"]["war_start"]):
            idx = find_team_idx(w["result"]["guilds"], OUR_GUILD)
            opp = ", ".join(opponent_names(w["result"], idx)) or w["slug"]
            NAV_WARS[season_n].append((w["slug"], opp, w.get("outcome")))
    NAV_SEASONS["raid"] = sorted(medals_mod.raid_seasons(), reverse=True) if medals_mod.season_files() else []

    for w in all_wars:
        render_war_page(w["slug"], w["result"], w["season"], w.get("outcome"), active_uids, w.get("war_number"))

    for season, season_wars in seasons.items():
        render_season_page(season, season_wars, active_uids)

    war_rank = compute_war_rank(seasons, active_uids)
    render_index(seasons, active_uids, war_rank)
    render_home(all_wars, seasons)
    render_strategy_index(all_wars)
    render_simulation_page(all_wars)
    render_simulation_board_page()
    render_defenses_page(all_wars)
    members = {r["uid"] for r in rosters_mod.load_rosters()}
    medals = compute_medals(seasons)
    war_metas = war_archetype_units(all_wars)
    write_war_archetypes_data(war_metas)
    render_players_pages(war_rank, raid_rank=medals_mod.raid_ranking(members), medals=medals, badges=compute_badges(seasons, medals), recaps=war_recap(seasons, war_rank), war_metas=war_metas)
    render_profile_page()
    render_next_season_page()
    render_replay_page()
    render_replay_pages()
    render_raid_pages(all_wars)
    render_metas_page(all_wars)
    render_raid_simulation_page(all_wars)
    for w in all_wars:
        render_war_strategy_page(w["slug"], w["result"], w["season"])
    print(f"Generated {len(all_wars)} war page(s), {len(seasons)} season page(s) + index.html into {DOCS_DIR}")


if __name__ == "__main__":
    main()

"""
Medals shown on the player pages (Onslaught badge art) and the raid ranking:
  * best all-time relative damage per raid boss and sub-boss (every season and difficulty, the % above the guild average, no bombs,
    finishes, from Legendary 4 up; one-shots count) -> top 5 members (orange / teal / gold / grey / brown = Onslaught mythic / legendary / epic frames, then the epic frame recoloured), from the raid
    history in data/raid/ (fetch_raid.py, guild key, seasons 100 to the latest);
  * median guild-war battle score >= 1600 (1600 is the score cap, so "above 1600" can never happen) and
  * guild-war reliability > 90 % ((wins + finishes) / all tokens), both with the Onslaught "challenge" frame.
Every medal is shown on every page; the ones a player did not earn are greyed out.
"""
import glob
import json
import os
import statistics
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GUILD = os.environ.get("GUILD", "ljp")  # "ljp" (the guild of the site's owner) or "cabale" (the second guild: rosters only, see generate_site.py); one run = one guild
RAID_DIR = os.path.join(ROOT, "data", "raid" if GUILD == "ljp" else f"raid-{GUILD}")  # no raid history for the second guild (no guild key): the folder stays empty
FIRST_SEASON = 100  # the raid history kept for the medals, the ranking and the Raid / Boss pages starts here

# raid boss (API type, display name, [(sub-boss unitId, our unit id or art name, display name)]); the order is the order of the
# medals: each boss followed by its sub-bosses. Sub-boss art = the unit portrait (docs/assets/units) or docs/assets/bosses/<name>.
BOSSES = [
    ("Magnus", "Magnus", [("GuildBoss9MiniBoss1ThousSorcerer", "thousSorcerer", "Thaumachus"), ("GuildBoss9MiniBoss2ThousInfernalMaster", "thousInfernalMaster", "Abraxas")]),
    ("Lion", "Lion El'Jonson", [("GuildBoss12MiniBoss1DarkaTerminator", "darkaTerminator", "Baraqiel"), ("GuildBoss12MiniBoss2DarkaCompanion", "darkaCompanion", "Forcas")]),
    ("SilentKing", "Silent King", [("GuildBoss3Minion3NecroMenhir", "bosses:Menhir", "Menhir")]),
    ("Mortarion", "Mortarion", [("GuildBoss5MiniBoss1DeathRotbone", "deathRotbone", "Nauseous"), ("GuildBoss5MiniBoss2DeathBlightbringer", "deathBlightbringer", "Corrodius")]),
    ("Ghazghkull", "Ghazghkull", [("GuildBoss4MiniBoss1OrksBigMek", "orksBigMek", "Gibbascrapz"), ("GuildBoss4MiniBoss2OrksNob", "orksNob", "Tanksmasha")]),
    ("BelisariusRW", "Belisarius Cawl", [("GuildBoss10MiniBoss1AdmecMarshall", "admecMarshall", "Tan Gi'da"), ("GuildBoss10MiniBoss2AdmecManipulus", "admecManipulus", "Actus")]),
    ("Riptide", "Riptide", [("GuildBoss11MiniBoss1TauMarksman", "tauMarksman", "Sho'syl"), ("GuildBoss11MiniBoss2TauCrisis", "tauCrisis", "Re'vas")]),
    ("ScreamerKiller", "Screamer-Killer", [("GuildBoss6MiniBoss1TyranNeurothrope", "tyranNeurothrope", "Neurothrope"), ("GuildBoss6MiniBoss2TyranWingedPrime", "tyranWingedPrime", "Winged Prime")]),
    ("AvatarOfKhaine", "Avatar de Khaine", [("GuildBoss8MiniBoss1EldarAutarch", "eldarAutarch", "Aethana"), ("GuildBoss8MiniBoss2EldarFarseer", "eldarFarseer", "Eldryon")]),
    ("RogalDorn", "Rogal Dorn", [("GuildBoss7MiniBoss1AstraPrimarisPsy", "astraPrimarisPsy", "Sibyll"), ("GuildBoss7MiniBoss2AstraOrdnance", "astraOrdnance", "Thaddeus")]),
    # the very first raid bosses (seasons before ~100): three variants of each, merged into one medal
    ("Tervigon", "Tervigon", [("TyranPrimus", "bosses:TyranPrimus", "Tyranide Primus")]),
    ("HiveTyrant", "Tyran des Ruches", []),
]

# API boss types / sub-boss units that share one medal
BOSS_ALIAS = {
    "TervigonLeviathan": "Tervigon", "TervigonKronos": "Tervigon", "TervigonGorgon": "Tervigon",
    "HiveTyrantLeviathan": "HiveTyrant", "HiveTyrantKronos": "HiveTyrant", "HiveTyrantGorgon": "HiveTyrant",
    "Belisarius": "BelisariusRW",  # the first Belisarius raid, same boss as the later one
}


def slots():
    """The medals in display order: [{key, name, art}]; key = boss type (main boss) or sub-boss unitId."""
    out = []
    for btype, name, subs in BOSSES:
        out.append({"key": btype, "name": name, "art": f"bosses/{btype}.webp"})
        for unit_id, art, sub_name in subs:
            path = f"bosses/{art.split(':', 1)[1]}.webp" if art.startswith("bosses:") else f"units/{art}.webp"
            out.append({"key": unit_id, "name": f"{sub_name} ({name})", "art": path})
    return out


TOKENS_PER_SEASON = 27  # a player who plays fewer tokens than this in a season has lost the difference (and 1/27 of the damage per lost token)
MEDAL_RANKS = 5  # boss medals go to the top 5 members of each boss


def _medal_key(e):
    """Main boss encounters are keyed by boss type, sub-boss encounters by the sub-boss unit."""
    if e.get("encounterType") == "Boss":
        return BOSS_ALIAS.get(e["type"], e["type"])
    if e.get("encounterType") == "SideBoss":
        unit = e.get("unitId") or ""
        return "TyranPrimus" if unit.startswith("GuildBoss1MiniBoss") else unit
    return None


# A season has 5 Legendary bosses (the API's `set` 0-4, in the order they are fought) and 3 Mythic ones (set 0-2); `tier` is only the
# loop count (4, 6, 8... for Legendary, 5, 7, 9... for Mythic). Only the attacks from the 4th Legendary boss ("Legendary 4", set 3) up
# count for the relative damage, the ranking and the medals: Legendary 4 and 5, then every Mythic boss.
MIN_LEGENDARY_SET = 3


def _counts_for_rank(e):
    rarity = e.get("rarity")
    return rarity == "Mythic" or (rarity == "Legendary" and e.get("set", 0) >= MIN_LEGENDARY_SET)


def _is_one_shot(e):
    """A kill from full HP in a single attack (its damage is the boss's whole HP, a real figure, unlike a finishing blow's)."""
    return e.get("remainingHp", 1) == 0 and e.get("damageDealt", 0) >= e.get("maxHp", 1 << 60)


def _valid(e):
    """An attack that counts: Legendary 4 or higher (see _counts_for_rank), no bomb, and no finishing blow (a kill after earlier damage: its damage is
    only what was left of the boss); every one-shot counts, at the boss's full HP."""
    if _medal_key(e) is None or e.get("damageType") == "Bomb" or not _counts_for_rank(e):
        return False
    return e.get("remainingHp", 1) > 0 or _is_one_shot(e)


def boss_relative(members=None):
    """medal key -> {uid: (mean relative damage, attacks)} over every season and every difficulty tier ("all time, all rarity"):
    each regular attack is compared with the guild's average hit on the same boss / sub-boss that season (see
    raid_seasons), and a player's figure on a boss is the mean over all their attacks on it. Only the current members (`members`)
    compete, so a former member never takes a place."""
    acc = defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
    for data in raid_seasons().values():
        for uid, p in data["players"].items():
            if members is not None and uid not in members:
                continue
            for key, (m, n) in p["by_key"].items():
                a = acc[key][uid]
                a[0] += m * n
                a[1] += n
    return {key: {uid: (tot / n, n) for uid, (tot, n) in d.items() if n} for key, d in acc.items()}


def compute(scores, win_rate, members=None):
    """uid -> {"bosses": {medal key: {"rank": 1-5 | None, "rel": mean relative damage, "n": attacks, "position", "of"}}, "median",
    "reliability"}; `scores` = uid -> battle scores, `win_rate` = uid -> reliability (0-1). A boss medal goes to the five members
    with the best all-time relative damage on that boss (equal figures share a rank); position / field are kept for everybody."""
    relative = boss_relative(members)
    out = {}
    uids = set(scores) | set(win_rate) | {u for f in relative.values() for u in f}
    for uid in uids:
        bosses = {}
        for slot in slots():
            key = slot["key"]
            field = relative.get(key, {})
            mine = field.get(uid)
            position = 1 + sum(1 for v in field.values() if v[0] > mine[0]) if mine else None
            bosses[key] = {"rank": position if position and position <= MEDAL_RANKS else None, "rel": mine[0] if mine else None,
                           "n": mine[1] if mine else 0, "position": position, "of": len(field)}
        out[uid] = {
            "bosses": bosses,
            "median": statistics.median(scores[uid]) if scores.get(uid) else None,
            "reliability": win_rate.get(uid),
        }
    return out


ROLE_LABELS = {"LEADER": "Chef", "COLEADER": "Co-chef", "CO_LEADER": "Co-chef", "CO-LEADER": "Co-chef", "OFFICER": "Officier"}


def guild_roles():
    """uid -> role label ("Chef", "Co-chef", "Officier") from data/raid/guild.json (fetch_raid.py); ordinary members are left out."""
    path = os.path.join(RAID_DIR, "guild.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        members = json.load(f).get("guild", {}).get("members", [])
    return {m["userId"]: ROLE_LABELS[m["role"].upper()] for m in members if m.get("role", "").upper() in ROLE_LABELS}


MIN_ATTACKS = 1   # no threshold: any player with a counted attack in a season is ranked for it
MIN_SEASONS = 1   # ... and any player with a ranked season is ranked overall


def season_files():
    out = {}
    for path in sorted(glob.glob(os.path.join(RAID_DIR, "season-*.json"))):
        n = int(os.path.basename(path).split("-")[1].split(".")[0])
        if n < FIRST_SEASON:  # older files left on disk are ignored
            continue
        with open(path, encoding="utf-8") as f:
            out[n] = json.load(f).get("entries", [])
    return out


def raid_seasons():
    """season -> {"players": {uid: {score, n, rank, by_key: {medal key: (mean relative damage, attacks)}}}, "keys": [medal keys
    played that season, in medal order], "field": players ranked}.
    Relative damage = an attack from Legendary 4 up (no bomb, no finish; one-shots count) compared with the guild's average hit on the same boss /
    sub-boss over the whole season (every level and loop together); a player's score is the mean over their attacks, then cut by 1/27 per token short of 27 in the season (a season in progress is not cut). Everybody who played the
    season (former members included) is ranked on it."""
    order = [slot["key"] for slot in slots()]
    mean = lambda v: sum(v) / len(v)
    out = {}
    for season, entries in season_files().items():
        hits = [e for e in entries if _valid(e)]
        coarse = defaultdict(list)  # the season's hits on each boss / sub-boss, whatever the level or the loop (tier)
        for e in hits:
            coarse[_medal_key(e)].append(e["damageDealt"])
        rel_all, rel_key = defaultdict(list), defaultdict(lambda: defaultdict(list))
        for e in hits:
            base = mean(coarse[_medal_key(e)])
            if base > 0:
                r = e["damageDealt"] / base - 1
                rel_all[e["userId"]].append(r)
                rel_key[e["userId"]][_medal_key(e)].append(r)
        # tokens = every attack of the season that is not a bomb (finishing blows and one-shots included, whatever the boss)
        tokens = defaultdict(int)
        for e in entries:
            if e.get("damageType") != "Bomb":
                tokens[e["userId"]] += 1
        complete = max(tokens.values(), default=0) >= TOKENS_PER_SEASON  # a season in progress is not penalised yet

        def adjusted(uid, raw):
            """Relative damage per available token: the damage ratio (1 + relative) is cut by the share of the 27 tokens left unplayed,
            so each lost token costs 1/27 of the damage, whether the player is above or below the guild average."""
            if not complete:
                return raw
            return (1 + raw) * min(1.0, tokens[uid] / TOKENS_PER_SEASON) - 1

        scored = sorted(((adjusted(u, mean(v)), mean(v), u) for u, v in rel_all.items() if len(v) >= MIN_ATTACKS), reverse=True)
        players = {
            uid: {"score": score, "raw": raw, "n": len(rel_all[uid]), "rank": rank, "tokens": tokens[uid],
                  "lost": max(0, TOKENS_PER_SEASON - tokens[uid]) if complete else None,
                  "by_key": {k: (mean(v), len(v)) for k, v in rel_key[uid].items()}}
            for rank, (score, raw, uid) in enumerate(scored, 1)
        }
        if not players:  # a season with no counted attack yet
            continue
        keys = [k for k in order if any(k in p["by_key"] for p in players.values())]
        out[season] = {"players": players, "keys": keys, "field": len(scored)}
    return out


def raid_recap(ranking):
    """The data of the "Récap des saisons" dialog (raid-attacks.js) for the players of a raid_ranking: per player, rank, mean score and, per season (latest first),
    score, rank, field, attacks, tokens played and lost."""
    seasons = raid_seasons()
    order = sorted(seasons, reverse=True)
    return {"per": TOKENS_PER_SEASON, "field": len(ranking),
            "p": {uid: {"k": info["rank"], "a": round(info["avg_rel"] / 100, 6),
                        "s": [[n, round(seasons[n]["players"][uid]["score"], 6), seasons[n]["players"][uid]["rank"], seasons[n]["field"], seasons[n]["players"][uid]["n"],
                               seasons[n]["players"][uid]["tokens"], seasons[n]["players"][uid]["lost"]] for n in order if uid in seasons[n]["players"]]}
                  for uid, info in ranking.items()}}


def raid_ranking(members):
    """uid -> {rank, of, avg_season_rank, seasons, avg_rel} for the current members: the members ordered by their Score, the mean of
    their season scores (relative damage cut by the lost tokens, see raid_seasons), ties by the average season rank. The guild average is taken over the whole season."""
    per_player = defaultdict(list)  # uid -> [(season rank, season score)]
    for season, data in raid_seasons().items():
        for uid, p in data["players"].items():
            if uid in members:
                per_player[uid].append((p["rank"], p["score"]))
    rows = [(uid, sum(r for r, _ in v) / len(v), sum(sc for _, sc in v) / len(v), len(v)) for uid, v in per_player.items() if len(v) >= MIN_SEASONS]
    rows.sort(key=lambda r: (-r[2], r[1]))  # by the Score (mean of the season scores, lost tokens included), ties by the average season rank
    return {uid: {"rank": i, "of": len(rows), "avg_season_rank": round(m, 1), "seasons": n, "avg_rel": round(100 * rel_, 1)}
            for i, (uid, m, rel_, n) in enumerate(rows, 1)}

def attack_kind(e):
    """"OS" = a kill from full HP in one attack, "Finish" = a kill after earlier damage (only what was left of the boss), "Attaque" otherwise."""
    if e.get("remainingHp", 1) > 0:
        return "Attaque"
    return "OS" if _is_one_shot(e) else "Finish"


def level_label(e):
    """The boss level as the game orders them inside a season: Legendary bosses L1-L5 (the API's `set` 0-4), Mythic ones M1-M3 (set 0-2)."""
    return ("L" if e.get("rarity") == "Legendary" else "M") + str(e.get("set", 0) + 1)


def _load_raid_maps():
    path = os.path.join(ROOT, "data", "raid_maps.json")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return {int(season): stages for season, stages in json.load(f)["seasons"].items()}


RAID_MAPS = _load_raid_maps()  # season -> {stage: [first prime's board, boss's board, second prime's board]} (data/raid_maps.json)
_MAP_SLOT = {0: 1, 1: 0, 2: 2}  # the API's encounterIndex (0 boss, 1 and 2 the primes) -> place in the triple of boards


def attack_map(season, e):
    """The board (e.g. "GB_Magnus_01") an attack was played on, None when the season's maps are not known (data/raid_maps.json)."""
    triple = RAID_MAPS.get(season, {}).get(level_label(e))
    return triple[_MAP_SLOT.get(e.get("encounterIndex", 0), 1)] if triple else None


def map_label(board):
    """"GB_Magnus_support_06" -> "Magnus support 06" (the name the map pages and the dialogs show)."""
    return board.replace("GB_", "", 1).replace("_", " ") if board else ""


def season_attacks():
    """season -> every attack of L4, L5, M1, M2 and M3 (no bomb) as {uid, key, lvl, tier, dmg, kind, rel, heroes, mow, at}: `rel` is the damage compared
    with the guild's average hit on the same boss / sub-boss that season (the same base as raid_seasons), None for a finishing blow
    (not counted); `heroes` / `mow` are the unit ids of the team, `at` the completion time."""
    mean = lambda v: sum(v) / len(v)
    out = {}
    for season, entries in season_files().items():
        coarse = defaultdict(list)  # the season's hits on each boss / sub-boss, whatever the level or the loop (tier)
        for e in entries:
            if _valid(e):
                coarse[_medal_key(e)].append(e["damageDealt"])
        rows = []
        for e in entries:
            if e.get("damageType") == "Bomb" or _medal_key(e) is None or not _counts_for_rank(e):
                continue
            key, rel = _medal_key(e), None
            if _valid(e):
                base = mean(coarse[key])
                rel = e["damageDealt"] / base - 1 if base > 0 else None
            rows.append({"uid": e["userId"], "key": key, "lvl": level_label(e), "tier": e.get("tier"), "dmg": e["damageDealt"], "kind": attack_kind(e), "rel": rel,
                         "heroes": [h["unitId"] for h in e.get("heroDetails") or []], "mow": (e.get("machineOfWarDetails") or {}).get("unitId"),
                         "at": e.get("completedOn") or 0, "map": attack_map(season, e)})
        out[season] = rows
    return out


def bomb_records():
    """{"max": {uid: [seasons]}, "min": {uid: [seasons]}}: who dealt the biggest and who the smallest bomb of each stored season (the biggest / smallest `damageDealt` of a
    Bomb attack of that season; players who tie share it)."""
    out = {"max": defaultdict(list), "min": defaultdict(list)}
    for season, entries in season_files().items():
        bombs = [e for e in entries if e.get("damageType") == "Bomb" and e.get("damageDealt")]
        if not bombs:
            continue
        hi, lo = max(e["damageDealt"] for e in bombs), min(e["damageDealt"] for e in bombs)
        for uid in {e["userId"] for e in bombs if e["damageDealt"] == hi}:
            out["max"][uid].append(season)
        for uid in {e["userId"] for e in bombs if e["damageDealt"] == lo}:
            out["min"][uid].append(season)
    return out

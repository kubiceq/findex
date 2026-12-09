import requests
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timezone

NHL_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; findex-bot/1.0)"}
BROWSER_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_FILE = os.path.join(DATA_DIR, "cache.json")
INJURIES_FILE = os.path.join(DATA_DIR, "injuries.json")
CAPWAGES_FILE = os.path.join(DATA_DIR, "capwages.json")
HISTORY_DIR = os.path.join(DATA_DIR, "history")
NHL_BASE = "https://api.nhle.com/stats/rest/en"
ESPN_INJURIES = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries"
CAPWAGES_TEAM = "https://capwages.com/teams/{}"
CAPWAGES_TTL = 6 * 3600  # 32 pages x ~1.3 MB, no need to scrape every 2h run


def current_season():
    """Newest season the NHL lists; falls back to a date guess (season starts in autumn)."""
    try:
        r = requests.get("https://api-web.nhle.com/v1/standings-season", headers=NHL_HEADERS, timeout=15)
        r.raise_for_status()
        return str(max(s["id"] for s in r.json()["seasons"]))
    except Exception as e:
        print(f"  !! Season lookup failed: {e}. Guessing from date.")
        now = datetime.now()
        start = now.year if now.month >= 9 else now.year - 1
        return f"{start}{start + 1}"


def fetch_teams():
    """The 32 current clubs from today's standings: abbrev -> full name."""
    r = requests.get("https://api-web.nhle.com/v1/standings/now", headers=NHL_HEADERS, timeout=15)
    r.raise_for_status()
    return {t["teamAbbrev"]["default"]: t["teamName"]["default"] for t in r.json().get("standings", [])}


def fetch_all_abbrevs():
    """Every franchise the NHL ever listed: normalized full name -> triCode (covers ARI, old names)."""
    r = requests.get(f"{NHL_BASE}/team", headers=NHL_HEADERS, timeout=15)
    r.raise_for_status()
    return {norm(t["fullName"]): t["triCode"] for t in r.json().get("data", []) if t.get("triCode")}


def fetch_games(report, season, kind="team"):
    """One row per team-game (or goalie-game) for the regular season."""
    url = (
        f"{NHL_BASE}/{kind}/{report}"
        f"?isAggregate=false&isGame=true&start=0&limit=-1"
        f"&cayenneExp=gameTypeId%3D2%20and%20seasonId%3D{season}"
    )
    r = requests.get(url, headers=NHL_HEADERS, timeout=60)
    r.raise_for_status()
    return r.json().get("data", [])


def by_team_game(rows):
    return {(r["teamId"], r["gameId"]): r for r in rows}


def game_result(s):
    if s.get("wins"):
        return "W"
    return "OTL" if s.get("otLosses") else "L"


def build_game_logs(season):
    """Per team, the list of games (oldest first) with the raw counts behind each F-Index stat."""
    print("  -> Fetching per-game summary...")
    summary = fetch_games("summary", season)
    print(f"  <- Got {len(summary)} team-games.")
    pp = by_team_game(fetch_games("powerplay", season))
    pk = by_team_game(fetch_games("penaltykill", season))
    lt = by_team_game(fetch_games("leadingtrailing", season))

    print("  -> Fetching per-game goalie saves...")
    goalie = {}
    for g in fetch_games("summary", season, kind="goalie"):
        key = (g.get("teamAbbrev"), g["gameId"])
        sv, sa = goalie.get(key, (0, 0))
        goalie[key] = (sv + (g.get("saves") or 0), sa + (g.get("shotsAgainst") or 0))

    teams = {}
    for s in summary:
        key = (s["teamId"], s["gameId"])
        p, k, l = pp.get(key, {}), pk.get(key, {}), lt.get(key, {})
        # trailing after the 1st or 2nd period, both samples pooled (as before)
        trail_w = trail_n = 0
        for per in (1, 2):
            w = l.get(f"winsTrailPeriod{per}") or 0
            trail_w += w
            trail_n += w + (l.get(f"lossTrailPeriod{per}") or 0) + (l.get(f"otLossTrailPeriod{per}") or 0) \
                + (l.get(f"tiesTrailPeriod{per}") or 0)
        teams.setdefault(s["teamId"], {"teamFullName": s.get("teamFullName"), "games": []})["games"].append({
            "gameId": s["gameId"],
            "date":   s.get("gameDate"),
            "opp":    s.get("opponentTeamAbbrev"),
            "home":   s.get("homeRoad") == "H",
            "res":    game_result(s),
            "gf":     s.get("goalsFor") or 0,
            "ga":     s.get("goalsAgainst") or 0,
            "ppG":    p.get("powerPlayGoalsFor") or 0,
            "ppO":    p.get("ppOpportunities") or 0,
            "pkGA":   k.get("ppGoalsAgainst") or 0,
            "pkTS":   k.get("timesShorthanded") or 0,
            "trW":    trail_w,
            "trN":    trail_n,
        })
    for t in teams.values():
        t["games"].sort(key=lambda g: (g["date"] or "", g["gameId"]))
    return teams, goalie


def ratio(num, den):
    return num / den if den else None


def main(season=None):
    """No season: the current one into cache.json (+ injuries). With a season: data/history/<season>.json."""
    os.makedirs(DATA_DIR, exist_ok=True)
    history = season is not None
    season = season or current_season()
    print(f"=== Fetching NHL data for season {season} ===")

    if history:
        name_to_abbrev = fetch_all_abbrevs()
    else:
        nhl_teams = fetch_teams()
        name_to_abbrev = {norm(n): a for a, n in nhl_teams.items()}
    logs, goalie = build_game_logs(season)

    teams = []
    for team_id, t in logs.items():
        abbrev = name_to_abbrev.get(norm(t["teamFullName"] or ""), "")
        games = t["games"]
        for g in games:
            g["sv"], g["sa"] = goalie.get((abbrev, g["gameId"]), (0, 0))
        tot = lambda f: sum(g[f] for g in games)
        teams.append({
            "teamId":       team_id,
            "teamAbbrev":   abbrev,
            "teamFullName": t["teamFullName"] or abbrev,
            # season totals, same definitions as the per-window numbers in the UI
            "ppPct":        ratio(tot("ppG"), tot("ppO")),
            "pkPct":        1 - ratio(tot("pkGA"), tot("pkTS")) if tot("pkTS") else None,
            "svPct":        ratio(tot("sv"), tot("sa")),
            "trailWinPct":  ratio(tot("trW"), tot("trN")),
            "games":        games,
        })

    cache = {
        "updated": datetime.now(timezone.utc).isoformat(),
        "season": season,
        "teams": teams,
    }
    out_file = CACHE_FILE
    if history:
        os.makedirs(HISTORY_DIR, exist_ok=True)
        out_file = os.path.join(HISTORY_DIR, f"{season}.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(cache, f)
    print(f"\n=== Done. {len(teams)} teams written to {out_file} ===")
    if history:
        return

    try:
        fetch_injuries(season, nhl_teams)
    except Exception as e:
        print(f"  !! Injury fetch failed: {e}")


# ---------------------------------------------------------------- injuries + cap hits

def norm(name):
    """'Montréal Canadiens' / 'Montreal Canadiens' -> 'montreal_canadiens'."""
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", name).strip("_")


def player_key(name):
    """CapWages 'Mintyukov, Pavel' and ESPN 'Pavel Mintyukov' map to the same key."""
    if "," in name:
        last, first = name.split(",", 1)
        name = f"{first} {last}"
    return norm(name)


def money(s):
    try:
        return int(float(re.sub(r"[^0-9.]", "", s)))
    except (TypeError, ValueError):
        return None


def season_label(season):
    return f"{season[:4]}-{season[6:8]}"  # 20262027 -> 2026-27


def current_cap_hit(player, label):
    """Cap hit this team carries for the season (after any retention by a former team)."""
    for c in player.get("contracts") or []:
        for d in c.get("details") or []:
            if d.get("season") != label:
                continue
            retained = (d.get("retention") or {}).get("*")
            return money(retained["capHit"] if retained else d.get("capHit"))
    return None


def scrape_capwages_team(slug, label):
    r = requests.get(CAPWAGES_TEAM.format(slug), headers=BROWSER_HEADERS, timeout=30)
    r.raise_for_status()
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
    page = json.loads(m.group(1))["props"]["pageProps"]
    players = {}
    for section, plist in (page.get("data", {}).get("roster") or {}).items():
        for p in plist:
            players[player_key(p["name"])] = {
                "name":    p["name"],
                "pos":     p.get("pos"),
                "status":  p.get("status"),            # NHL / IR / LTIR / SOIR
                "injury":  (p.get("injury") or {}).get("type"),
                "since":   (p.get("injury") or {}).get("updated_at"),
                "capHit":  current_cap_hit(p, label),
            }
    summary = page.get("teamSummary") or {}
    return {
        "players":    players,
        "capTotal":   summary.get("capHit", {}).get("total"),
        "capSpace":   summary.get("capSpace"),
        "upperLimit": summary.get("upperLimit"),
        "ltirRelief": summary.get("ltir"),
    }


def load_capwages(season, nhl_teams):
    """CapWages team pages, re-scraped at most every CAPWAGES_TTL seconds."""
    if os.path.exists(CAPWAGES_FILE):
        with open(CAPWAGES_FILE, encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("season") == season and time.time() - cached.get("fetchedAt", 0) < CAPWAGES_TTL:
            return cached["teams"]

    label = season_label(season)
    print(f"  -> Scraping CapWages ({len(nhl_teams)} teams)...")
    teams = {}
    for abbrev, name in sorted(nhl_teams.items()):
        try:
            teams[abbrev] = scrape_capwages_team(norm(name), label)
        except Exception as e:
            print(f"  !! CapWages {abbrev}: {e}")
        time.sleep(1)
    with open(CAPWAGES_FILE, "w", encoding="utf-8") as f:
        json.dump({"season": season, "fetchedAt": time.time(), "teams": teams}, f)
    print(f"  <- CapWages: {len(teams)} teams.")
    return teams


CAPWAGES_INJURED = {"IR": "Injured Reserve", "LTIR": "Long-Term IR", "SOIR": "Season-Opening IR"}


def fetch_injuries(season, nhl_teams):
    print("  -> Fetching ESPN injuries...")
    r = requests.get(ESPN_INJURIES, headers=BROWSER_HEADERS, timeout=20)
    r.raise_for_status()
    espn = {}
    name_to_abbrev = {norm(n): a for a, n in nhl_teams.items()}
    for t in r.json().get("injuries", []):
        abbrev = name_to_abbrev.get(norm(t.get("displayName", "")))
        if abbrev:
            espn[abbrev] = t.get("injuries", [])
    print(f"  <- ESPN: {sum(len(v) for v in espn.values())} injured players.")

    capwages = load_capwages(season, nhl_teams)

    teams = []
    for abbrev, name in sorted(nhl_teams.items()):
        cw = capwages.get(abbrev) or {}
        roster = cw.get("players", {})
        by_last = {}
        for key, p in roster.items():
            by_last.setdefault(norm(p["name"].split(",")[0]), []).append(key)
        injured = {}
        for i in espn.get(abbrev, []):
            a = i.get("athlete", {})
            key = player_key(a.get("displayName", ""))
            if key not in roster:
                # first-name variants (Matt/Matthew, Egor/Yegor): fall back to a unique surname
                same_last = by_last.get(norm(a.get("lastName", "")), [])
                if len(same_last) == 1:
                    key = same_last[0]
            cwp = roster.get(key, {})
            details = i.get("details") or {}
            injured[key] = {
                "name":       a.get("displayName"),
                "pos":        cwp.get("pos") or (a.get("position") or {}).get("abbreviation"),
                "status":     i.get("status"),
                "capStatus":  cwp.get("status"),
                "injury":     details.get("type") or cwp.get("injury"),
                "since":      (i.get("date") or "")[:10] or None,
                "returnDate": details.get("returnDate"),
                "comment":    i.get("shortComment"),
                "capHit":     cwp.get("capHit"),
            }
        # players CapWages carries on IR/LTIR that ESPN's list misses
        for key, p in roster.items():
            if p["status"] in CAPWAGES_INJURED and key not in injured:
                last, _, first = p["name"].partition(", ")
                injured[key] = {
                    "name":       f"{first} {last}".strip(),
                    "pos":        p["pos"],
                    "status":     CAPWAGES_INJURED[p["status"]],
                    "capStatus":  p["status"],
                    "injury":     p.get("injury"),
                    "since":      None,
                    "returnDate": None,
                    "comment":    None,
                    "capHit":     p.get("capHit"),
                }
        players = sorted(injured.values(), key=lambda p: -(p["capHit"] or 0))
        teams.append({
            "teamAbbrev":   abbrev,
            "teamFullName": name,
            "capTotal":     cw.get("capTotal"),
            "capSpace":     cw.get("capSpace"),
            "upperLimit":   cw.get("upperLimit"),
            "ltirRelief":   cw.get("ltirRelief"),
            "injuredCap":   sum(p["capHit"] or 0 for p in players),
            "players":      players,
        })

    with open(INJURIES_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(), "season": season, "teams": teams}, f)
    print(f"=== Injuries for {len(teams)} teams written to {INJURIES_FILE} ===")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", help="past season like 20242025 -> data/history/<season>.json")
    main(ap.parse_args().season)

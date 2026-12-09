import json
import os
import time
import requests
import findex_calc
from concurrent.futures import ThreadPoolExecutor
from flask import Flask, jsonify, render_template, request
from datetime import datetime, timezone, date

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CACHE_FILE = os.path.join(DATA_DIR, "cache.json")
INJURIES_FILE = os.path.join(DATA_DIR, "injuries.json")

app = Flask(__name__, template_folder=os.path.join(BASE_DIR, "templates"))

cache = {}
_cache_mtime = None

NHL_WEB = "https://api-web.nhle.com/v1"
NHL_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; findex-bot/1.0)"}
STANDINGS_TTL = 15 * 60
_standings_cache = {}  # key -> (fetched_at, payload)


def load_cache():
    """(Re)load cache.json whenever the fetcher has rewritten it."""
    global cache, _cache_mtime
    if os.path.exists(CACHE_FILE):
        mtime = os.path.getmtime(CACHE_FILE)
        if mtime == _cache_mtime:
            return
        with open(CACHE_FILE, encoding="utf-8") as f:
            cache = json.load(f)
        _cache_mtime = mtime
        print(f"[cache] Loaded {len(cache.get('teams', []))} teams from {CACHE_FILE}")
    else:
        print(f"[cache] WARNING: {CACHE_FILE} not found. Run fetcher.py first.")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/standings")
def standings_page():
    return render_template("standings.html")


@app.route("/injuries")
def injuries_page():
    return render_template("injuries.html")


@app.route("/goalies")
def goalies_page():
    return render_template("goalies.html")


_injuries = {"mtime": None, "data": None}


@app.route("/api/injuries")
def api_injuries():
    if not os.path.exists(INJURIES_FILE):
        return jsonify({"error": "Injury data not loaded. Run fetcher.py first."}), 503
    mtime = os.path.getmtime(INJURIES_FILE)
    if mtime != _injuries["mtime"]:
        with open(INJURIES_FILE, encoding="utf-8") as f:
            _injuries["data"] = json.load(f)
        _injuries["mtime"] = mtime
    return jsonify(_injuries["data"])


def _cached_get(key, url):
    hit = _standings_cache.get(key)
    if hit and time.time() - hit[0] < STANDINGS_TTL:
        return hit[1]
    r = requests.get(url, headers=NHL_HEADERS, timeout=15)
    r.raise_for_status()
    payload = r.json()
    _standings_cache[key] = (time.time(), payload)
    return payload


def _season_list():
    seasons = _cached_get("seasons", f"{NHL_WEB}/standings-season").get("seasons", [])
    # three-point system only makes sense from the shootout era onward
    return [s for s in seasons if s["id"] >= 20052006]


@app.route("/api/seasons")
def api_seasons():
    try:
        seasons = _season_list()
    except requests.RequestException as e:
        return jsonify({"error": f"NHL API error: {e}"}), 502
    return jsonify({"seasons": [s["id"] for s in reversed(seasons)]})


@app.route("/api/standings")
def api_standings():
    try:
        seasons = {s["id"]: s for s in _season_list()}
        season_id = request.args.get("season", type=int) or max(seasons)
        season = seasons.get(season_id)
        if not season:
            return jsonify({"error": f"Unknown season {season_id}"}), 404
        day = min(date.today().isoformat(), season["standingsEnd"])
        data = _cached_get(f"standings:{day}", f"{NHL_WEB}/standings/{day}")
    except requests.RequestException as e:
        return jsonify({"error": f"NHL API error: {e}"}), 502

    teams = []
    for t in data.get("standings", []):
        reg_w = t.get("regulationWins", 0)
        wins = t.get("wins", 0)
        ot_l = t.get("otLosses", 0)
        reg_l = t.get("losses", 0)
        # any game tied after 60 minutes is a draw: OT/SO wins + OT/SO losses
        draws = (wins - reg_w) + ot_l + t.get("ties", 0)
        teams.append({
            "teamAbbrev":   t["teamAbbrev"]["default"],
            "teamFullName": t["teamName"]["default"],
            "logo":         t.get("teamLogo"),
            "conference":   t.get("conferenceName"),
            "division":     t.get("divisionName"),
            "gp":           t.get("gamesPlayed", 0),
            "w":            reg_w,
            "d":            draws,
            "l":            reg_l,
            "gf":           t.get("goalFor", 0),
            "ga":           t.get("goalAgainst", 0),
            "pts":          2 * reg_w + draws,
            "nhlPts":       t.get("points", 0),
            "nhlRank":      t.get("leagueSequence"),
        })

    return jsonify({"season": season_id, "date": day, "teams": teams})


RECENT_STARTS = 5


def _goalie_log(pid, season):
    log = _cached_get(f"glog:{pid}:{season}", f"{NHL_WEB}/player/{pid}/game-log/{season}/2").get("gameLog", [])
    return sorted(log, key=lambda g: g["gameDate"], reverse=True)


@app.route("/api/goalies")
def api_goalies():
    """Every goalie who played for a team in a regular season, with season totals and recent form."""
    team = (request.args.get("team") or "").upper()
    season = request.args.get("season", type=int)
    if not team or not season:
        return jsonify({"error": "team and season are required"}), 400
    try:
        data = _cached_get(f"club:{team}:{season}", f"{NHL_WEB}/club-stats/{team}/{season}/2")
        goalies = [g for g in data.get("goalies", []) if g.get("gamesPlayed")]
        with ThreadPoolExecutor(max_workers=6) as ex:
            logs = list(ex.map(lambda g: _goalie_log(g["playerId"], season), goalies))
    except requests.RequestException as e:
        return jsonify({"error": f"NHL API error: {e}"}), 502

    out = []
    for g, log in zip(goalies, logs):
        log = [x for x in log if x.get("teamAbbrev") == team]   # traded goalies: only games for this team
        starts = [x for x in log if x.get("gamesStarted")]
        recent = starts[:RECENT_STARTS]
        r_sa = sum(x["shotsAgainst"] for x in recent)
        r_ga = sum(x["goalsAgainst"] for x in recent)
        out.append({
            "playerId":  g["playerId"],
            "name":      f'{g["firstName"]["default"]} {g["lastName"]["default"]}',
            "headshot":  g.get("headshot"),
            "gp":        g["gamesPlayed"],
            "gs":        g.get("gamesStarted", 0),
            "w":         g.get("wins", 0),
            "l":         g.get("losses", 0),
            "otl":       g.get("overtimeLosses", 0),
            "sa":        g.get("shotsAgainst", 0),
            "ga":        g.get("goalsAgainst", 0),
            "svPct":     g.get("savePercentage"),
            "gaa":       g.get("goalsAgainstAverage"),
            "so":        g.get("shutouts", 0),
            "toi":       g.get("timeOnIce", 0),
            "lastGame":  log[0]["gameDate"] if log else None,
            "lastStart": starts[0]["gameDate"] if starts else None,
            "recent":    {"n": len(recent), "sa": r_sa, "ga": r_ga,
                          "svPct": (r_sa - r_ga) / r_sa if r_sa else None,
                          "games": [{"date": x["gameDate"], "opp": x["opponentAbbrev"], "home": x["homeRoadFlag"] == "H",
                                     "decision": x.get("decision"), "sa": x["shotsAgainst"], "ga": x["goalsAgainst"]}
                                    for x in recent]},
        })
    out.sort(key=lambda g: (-g["gs"], -g["gp"]))
    return jsonify({"team": team, "season": season, "recentStarts": RECENT_STARTS, "goalies": out})


# ---------------------------------------------------------------- F-Index API (server-side)

HISTORY_DIR = os.path.join(DATA_DIR, "history")
_history = {}   # season -> (mtime, teams)
_timeline = {}  # (season, mtime, stats) -> payload


def season_teams(season):
    """Raw team game logs for a season: the live cache or data/history/<season>.json."""
    load_cache()
    if not season or season == cache.get("season"):
        return cache.get("season"), cache.get("teams")
    path = os.path.join(HISTORY_DIR, f"{season}.json")
    if not os.path.exists(path):
        return season, None
    mtime = os.path.getmtime(path)
    hit = _history.get(season)
    if not hit or hit[0] != mtime:
        with open(path, encoding="utf-8") as f:
            hit = (mtime, findex_calc.prepare(json.load(f)["teams"]))
        _history[season] = hit
    return season, hit[1]


def findex_args():
    n = request.args.get("n", default=0, type=int)
    if n not in (0, 5, 10, 15):
        raise ValueError("n must be 0, 5, 10 or 15")
    asof = request.args.get("asof") or None
    if asof:
        date.fromisoformat(asof)
    return n, findex_calc.parse_stats(request.args.get("stats")), asof


def no_data(season):
    return jsonify({"error": f"No data for season {season}. Run fetcher.py --season {season}."}), 404


@app.route("/api/findex")
def api_findex():
    try:
        n, stats, asof = findex_args()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    season, teams = season_teams(request.args.get("season"))
    if not teams:
        return no_data(season)
    table = findex_calc.findex_table(teams, n, stats, asof)
    return jsonify({"season": season, "n": n, "stats": stats, "asof": asof,
                    "updated": cache.get("updated", ""), "teams": table, "movers": findex_calc.movers(table)})


@app.route("/api/findex/movers")
def api_findex_movers():
    try:
        n, stats, asof = findex_args()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    season, teams = season_teams(request.args.get("season"))
    if not teams:
        return no_data(season)
    table = findex_calc.findex_table(teams, n, stats, asof, with_form=False)
    return jsonify({"season": season, "n": n, "asof": asof, **findex_calc.movers(table)})


def compact_row(t):
    """Timeline row: what a model needs, without the per-stat raw values."""
    row = {k: t[k] for k in ("teamAbbrev", "findexRank", "findexScore", "gp", "delta", "trend")}
    row["ranks"] = [t["ranks"][k] for k in findex_calc.STAT_ORDER]
    if "form" in t:
        row["form"] = {w: {k: f[k] for k in ("gp", "pts", "gf", "ga")} | {
            "homePts": f["home"]["pts"], "homeGp": f["home"]["gp"],
            "awayPts": f["away"]["pts"], "awayGp": f["away"]["gp"]} for w, f in t["form"].items()}
    return row


@app.route("/api/findex/timeline")
def api_findex_timeline():
    """F-Index as of every game day of a season (before that day's games), windows 0/5/10/15."""
    stats = findex_calc.parse_stats(request.args.get("stats"))
    season, teams = season_teams(request.args.get("season"))
    if not teams:
        return no_data(season)
    key = (season, cache.get("updated") if season == cache.get("season") else _history[season][0], tuple(stats))
    if key not in _timeline:
        if season == cache.get("season"):
            teams = findex_calc.prepare(teams)
        days = {}
        for d in findex_calc.game_dates(teams):
            days[d] = {str(n): [compact_row(t) for t in findex_calc.findex_table(teams, n, stats, d, with_form=(n == 0))]
                       for n in (0, 5, 10, 15)}
        _timeline.clear()  # one season at a time is plenty
        _timeline[key] = {"season": season, "stats": stats, "days": days}
    return jsonify(_timeline[key])


@app.route("/api/data")
def api_data():
    load_cache()
    if not cache or "teams" not in cache:
        return jsonify({"error": "Data not loaded. Run fetcher.py first."}), 503

    teams_out = []
    for t in cache["teams"]:
        teams_out.append({
            "teamId":       t.get("teamId"),
            "teamAbbrev":   t.get("teamAbbrev", ""),
            "teamFullName": t.get("teamFullName", ""),
            "ppPct":        t.get("ppPct"),
            "pkPct":        t.get("pkPct"),
            "svPct":        t.get("svPct"),
            "trailWinPct":  t.get("trailWinPct"),
            "games":        t.get("games", []),
        })

    return jsonify({
        "teams":   teams_out,
        "updated": cache.get("updated", ""),
        "season":  cache.get("season", ""),
    })


if __name__ == "__main__":
    os.makedirs(DATA_DIR, exist_ok=True)
    load_cache()
    app.run(host="0.0.0.0", port=5000, debug=os.environ.get("FLASK_DEBUG") == "1")
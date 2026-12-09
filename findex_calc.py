"""Server-side F-Index, a 1:1 port of the calculations in templates/index.html.

F-score = mean of a team's league ranks in the active stats (rank 1 = best value,
missing value = last rank + 1); the team with the lowest score is F-Index #1.
"""

STAT_KEYS = {"pp": "ppPct", "pk": "pkPct", "tr": "trailWinPct", "sv": "svPct"}
STAT_ORDER = ["ppPct", "pkPct", "trailWinPct", "svPct"]  # same order as STAT_DEFS
COUNT_FIELDS = ["ppG", "ppO", "pkGA", "pkTS", "trW", "trN", "sv", "sa"]
SPARK_POINTS = 10
SEASON_DELTA_GAMES = 5
FORM_WINDOWS = (5, 10, 15)
RESULT_POINTS = {"W": 2, "OTL": 1, "L": 0}


def parse_stats(arg):
    """'pp,sv' -> ['ppPct', 'svPct']; empty/None -> all four."""
    if not arg:
        return list(STAT_ORDER)
    keys = [STAT_KEYS.get(s.strip(), s.strip()) for s in arg.split(",") if s.strip()]
    return [k for k in STAT_ORDER if k in keys]


def ratio(a, b):
    return a / b if b else None


def games_before(team, asof):
    """A team's games played strictly before `asof` (YYYY-MM-DD), oldest first."""
    games = team.get("games") or []
    return [g for g in games if (g.get("date") or "") < asof] if asof else games


def prefix_sums(games):
    """cum[i][f] = sum of field f over games[:i], so any window is two lookups."""
    cum = [dict.fromkeys(COUNT_FIELDS, 0)]
    for g in games:
        prev = cum[-1]
        cum.append({f: prev[f] + (g.get(f) or 0) for f in COUNT_FIELDS})
    return cum


def window_stats(games, n, offset=0, cum=None):
    """Stats over the last n games (0 = all), ignoring the most recent `offset` games."""
    end = max(0, len(games) - offset)
    start = max(0, end - n) if n else 0
    cum = cum or prefix_sums(games)
    s = {f: cum[end][f] - cum[start][f] for f in COUNT_FIELDS}
    s["gp"] = end - start
    s["ppPct"] = ratio(s["ppG"], s["ppO"])
    s["pkPct"] = 1 - s["pkGA"] / s["pkTS"] if s["pkTS"] else None
    s["trailWinPct"] = ratio(s["trW"], s["trN"])
    s["svPct"] = ratio(s["sv"], s["sa"])
    return s


def compute_findex(teams, n, offset=0, stats=None):
    """League table for one window, sorted by F-Index rank (computeFIndex in index.html).

    `teams` is a list of {teamId, teamAbbrev, teamFullName, games[, cum]}, games already cut to
    as-of; `cum` (prefix_sums of the full game list) may be longer than games, only its head is used.
    """
    active = stats if stats is not None else STAT_ORDER
    result = [{"teamId": t["teamId"], "teamAbbrev": t["teamAbbrev"], "teamFullName": t["teamFullName"],
               **window_stats(t["games"], n, offset, t.get("cum"))} for t in teams]
    for key in STAT_ORDER:
        # stable sort, best value first; ties keep cache order like Array.sort in JS
        valid = sorted((t for t in result if t[key] is not None), key=lambda t: -t[key])
        ranks = {t["teamId"]: i + 1 for i, t in enumerate(valid)}
        for t in result:
            t[f"rank_{key}"] = ranks.get(t["teamId"], len(valid) + 1)
    for t in result:
        r = [t[f"rank_{k}"] for k in active]
        t["findexScore"] = sum(r) / len(r) if r else 0
    result.sort(key=lambda t: t["findexScore"])
    for i, t in enumerate(result):
        t["findexRank"] = i + 1
    return result


def rank_map(table):
    return {t["teamId"]: t["findexRank"] for t in table}


def form(games, n):
    """Results of the last n games: NHL W/OTL/L, 2-1-0 points, goals, home and away split."""
    sel = games[-n:]

    def summary(gs):
        return {
            "gp":  len(gs),
            "w":   sum(g["res"] == "W" for g in gs),
            "otl": sum(g["res"] == "OTL" for g in gs),
            "l":   sum(g["res"] == "L" for g in gs),
            "pts": sum(RESULT_POINTS.get(g["res"], 0) for g in gs),
            "gf":  sum(g.get("gf") or 0 for g in gs),
            "ga":  sum(g.get("ga") or 0 for g in gs),
        }

    out = summary(sel)
    out["results"] = [g["res"] for g in sel]
    out["home"] = summary([g for g in sel if g.get("home")])
    out["away"] = summary([g for g in sel if not g.get("home")])
    return out


def slope(points):
    """Least-squares slope of the non-null rank points per game step (negative = climbing)."""
    pts = [(i, r) for i, r in enumerate(points) if r is not None]
    if len(pts) < 2:
        return None
    mx = sum(i for i, _ in pts) / len(pts)
    my = sum(r for _, r in pts) / len(pts)
    den = sum((i - mx) ** 2 for i, _ in pts)
    return sum((i - mx) * (r - my) for i, r in pts) / den if den else None


def prepare(raw_teams):
    """Attach prefix sums once so repeated as-of tables (timeline) stay cheap."""
    return [{**t, "cum": prefix_sums(t.get("games") or [])} for t in raw_teams]


def findex_table(raw_teams, n=0, stats=None, asof=None, with_form=True):
    """Everything the F-Index page shows for one window, as data.

    Returns teams in F-Index order with stat values/ranks, Δ (same baseline as the page),
    the sparkline ranks of the last SPARK_POINTS games, their trend and the recent form.
    """
    teams = [{**t, "games": games_before(t, asof)} for t in raw_teams]
    played = {t["teamId"]: len(t["games"]) for t in teams}
    table = compute_findex(teams, n, 0, stats)

    # Δ: last-N window vs whole season, or season-to-date vs SEASON_DELTA_GAMES games ago
    base_offset = 0 if n else SEASON_DELTA_GAMES
    baseline = rank_map(compute_findex(teams, 0, base_offset, stats))
    history = [(k, rank_map(compute_findex(teams, n, k, stats))) for k in range(SPARK_POINTS - 1, 0, -1)]
    by_id = {t["teamId"]: t for t in teams}

    out = []
    for t in table:
        tid = t["teamId"]
        spark = [h[tid] if played[tid] > k else None for k, h in history] + [t["findexRank"]]
        s = slope(spark)
        row = {
            "teamId":       tid,
            "teamAbbrev":   t["teamAbbrev"],
            "teamFullName": t["teamFullName"],
            "findexRank":   t["findexRank"],
            "findexScore":  round(t["findexScore"], 4),
            "gp":           played[tid],
            "windowGp":     t["gp"],
            "stats":        {k: t[k] for k in STAT_ORDER},
            "ranks":        {k: t[f"rank_{k}"] for k in STAT_ORDER},
            "delta":        baseline[tid] - t["findexRank"] if played[tid] > base_offset else None,
            "spark":        spark,
            # ranks gained per game over the sparkline (positive = climbing the table)
            "trend":        round(-s, 4) if s is not None else None,
        }
        if with_form:
            games = by_id[tid]["games"]
            row["form"] = {str(w): form(games, w) for w in FORM_WINDOWS}
        out.append(row)
    return out


def movers(table, top=5):
    """Biggest risers and fallers by Δ (renderMovers in index.html)."""
    up = sorted((t for t in table if (t["delta"] or 0) > 0), key=lambda t: -t["delta"])[:top]
    down = sorted((t for t in table if (t["delta"] or 0) < 0), key=lambda t: t["delta"])[:top]
    pick = lambda ts: [{"teamAbbrev": t["teamAbbrev"], "findexRank": t["findexRank"], "delta": t["delta"]} for t in ts]
    return {"up": pick(up), "down": pick(down)}


def game_dates(raw_teams):
    return sorted({g["date"] for t in raw_teams for g in t.get("games") or [] if g.get("date")})

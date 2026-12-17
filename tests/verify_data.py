"""Hĺbková kontrola dát F-Indexu proti verejným zdrojom.

    python tests/verify_data.py                          # lokálny findex (http://127.0.0.1:5000)
    python tests/verify_data.py http://192.168.0.89:8146  # server

Kontroly:
  1. vnútorná konzistencia (každý zápas u oboch tímov zrkadlovo, žiadne nemožné hodnoty)
  2. úplnosť: všetky odohrané zápasy z rozpisov NHL
  3. oficiálna tabuľka NHL: zápasy, výhry, prehry, prehry po predĺžení, góly, doma / vonku
  4. ESPN zápas po zápase (iný poskytovateľ): výsledok, predĺženie, skóre po tretinách -> obraty,
     presilovky, zákroky
  5. ESPN súhrny tímov: zápasy, presilové góly, zákroky
  6. výpočet F-Indexu: nezávislý prepočet a JavaScript zo stránky vs /api/findex
  7. uzavreté sezóny (history/) vs konečné tabuľky NHL

Odpovede ESPN sa ukladajú do data/verify_cache/, opakovaný beh je rýchly.
Skončí kódom 1, ak niektorá kontrola zlyhá.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "verify_cache")
NHL = "https://api-web.nhle.com/v1"
ESPN = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
HEAD = {"User-Agent": "Mozilla/5.0 (compatible; findex-verify/1.0)"}
STATS = ["ppPct", "pkPct", "trailWinPct", "svPct"]

results = []  # (name, ok, detail)


def check(name, problems, total, note=""):
    ok = not problems
    results.append((name, ok, f"{total - len(problems)}/{total} OK" + (f" · {note}" if note else "")))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {total - len(problems)}/{total} OK{(' · ' + note) if note else ''}")
    for p in problems[:8]:
        print(f"        {p}")
    if len(problems) > 8:
        print(f"        ... a ďalších {len(problems) - 8}")


def info(text):
    print(f"INFO  {text}")


def get(url, cache_key=None, tries=4, keep=lambda data: True):
    path = os.path.join(CACHE, cache_key + ".json") if cache_key else None
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    for i in range(tries):
        try:
            r = requests.get(url, headers=HEAD, timeout=40)
            r.raise_for_status()
            data = r.json()
            break
        except requests.RequestException:
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))
    if path and keep(data):
        os.makedirs(CACHE, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    return data


def norm(name):
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", name)


# ---------------------------------------------------------------- 1. vnútorná konzistencia

def check_internal(teams):
    probs, n = [], 0
    by_game = defaultdict(list)
    for t in teams:
        dates = [g["date"] for g in t["games"]]
        if dates != sorted(dates):
            probs.append(f"{t['teamAbbrev']}: zápasy nie sú zoradené podľa dátumu")
        for g in t["games"]:
            n += 1
            by_game[g["gameId"]].append((t["teamAbbrev"], g))
            if not (0 <= g["ppG"] <= g["ppO"] and 0 <= g["pkGA"] <= g["pkTS"]):
                probs.append(f"{t['teamAbbrev']} {g['date']}: presilovky/oslabenia mimo rozsahu {g}")
            if not (0 <= g["sv"] <= g["sa"] and 0 <= g["trW"] <= g["trN"] <= 2):
                probs.append(f"{t['teamAbbrev']} {g['date']}: zákroky/obraty mimo rozsahu {g}")
            # po nájazdoch je skóre (bez gólu z nájazdov) nerozhodné: víťaz W, porazený OTL
            tied = g["gf"] == g["ga"]
            if tied and g["res"] == "L" or not tied and (g["res"] == "W") != (g["gf"] > g["ga"]):
                probs.append(f"{t['teamAbbrev']} {g['date']}: výsledok {g['res']} nesedí so skóre {g['gf']}:{g['ga']}")
            if g["trN"] and g["res"] == "W" and g["trW"] != g["trN"] or g["res"] != "W" and g["trW"]:
                probs.append(f"{t['teamAbbrev']} {g['date']}: obraty nesedia s výsledkom {g}")
    for gid, sides in by_game.items():
        if len(sides) != 2:
            probs.append(f"zápas {gid} je len pri {[s[0] for s in sides]}")
            continue
        (a, x), (b, y) = sides
        mirror = (x["gf"] == y["ga"] and x["ga"] == y["gf"] and x["ppG"] == y["pkGA"] and x["ppO"] == y["pkTS"]
                  and x["pkGA"] == y["ppG"] and x["pkTS"] == y["ppO"] and x["home"] != y["home"]
                  and x["opp"] == b and y["opp"] == a and x["date"] == y["date"]
                  and sorted([x["res"], y["res"]]) in (["L", "W"], ["OTL", "W"]))
        if not mirror:
            probs.append(f"zápas {gid} {a}-{b}: strany nie sú zrkadlové")
    check("1. Vnútorná konzistencia", probs, n, f"{len(by_game)} zápasov, {n} záznamov tím-zápas")
    return by_game


# ---------------------------------------------------------------- 2.+3. NHL rozpisy a tabuľka

def check_nhl(teams, season):
    sched_ids, probs = set(), []
    for t in teams:
        for g in get(f"{NHL}/club-schedule-season/{t['teamAbbrev']}/{season}").get("games", []):
            if g.get("gameType") == 2 and g.get("gameState") in ("OFF", "FINAL"):
                sched_ids.add(g["id"])
    have = {g["gameId"] for t in teams for g in t["games"]}
    for gid in sorted(sched_ids - have):
        probs.append(f"chýba odohraný zápas {gid}")
    for gid in sorted(have - sched_ids):
        probs.append(f"zápas {gid} nie je v rozpise NHL ako odohraný")
    check("2. Úplnosť (rozpisy NHL)", probs, len(sched_ids | have), f"NHL: {len(sched_ids)} odohraných zápasov")

    standings = {t["teamAbbrev"]["default"]: t for t in get(f"{NHL}/standings/now").get("standings", [])}
    probs = compare_standings(teams, standings)
    check("3. Oficiálna tabuľka NHL", probs, len(teams) * 9, "zápasy, V, P, PP, góly, doma/vonku za 32 tímov")


def compare_standings(teams, standings):
    probs = []
    for t in teams:
        s = standings.get(t["teamAbbrev"])
        if not s:
            probs.append(f"{t['teamAbbrev']}: nie je v tabuľke NHL")
            continue
        gs = t["games"]
        c = Counter(g["res"] for g in gs)
        home = Counter(g["res"] for g in gs if g["home"])
        road = Counter(g["res"] for g in gs if not g["home"])
        pairs = {
            "zápasy": (len(gs), s["gamesPlayed"]),
            "výhry": (c["W"], s["wins"]),
            "prehry": (c["L"], s["losses"]),
            "prehry po predĺžení": (c["OTL"], s["otLosses"]),
            # tabuľka NHL pripisuje víťazovi nájazdov 1 gól, štatistiky zápasov nie
            "strelené góly": (sum(g["gf"] for g in gs) + sum(g["res"] == "W" and g["gf"] == g["ga"] for g in gs), s["goalFor"]),
            "inkasované góly": (sum(g["ga"] for g in gs) + sum(g["res"] == "OTL" and g["gf"] == g["ga"] for g in gs), s["goalAgainst"]),
            "výhry doma": (home["W"], s["homeWins"]),
            "výhry vonku": (road["W"], s["roadWins"]),
            "prehry po predĺžení doma": (home["OTL"], s["homeOtLosses"]),
        }
        for k, (mine, nhl) in pairs.items():
            if mine != nhl:
                probs.append(f"{t['teamAbbrev']} {k}: findex {mine}, NHL {nhl}")
    return probs


# ---------------------------------------------------------------- 4.+5. ESPN

def espn_teams():
    data = get(f"{ESPN}/teams", "espn_teams")
    return [x["team"] for x in data["sports"][0]["leagues"][0]["teams"]]


def check_espn(teams, by_game, season):
    names = {norm(t["teamFullName"]): t["teamAbbrev"] for t in teams}
    et = espn_teams()
    abbr = {}
    ours = {t["teamAbbrev"] for t in teams}
    for x in et:
        a = names.get(norm(x["displayName"]))
        if not a and x["abbreviation"] in ours:
            a = x["abbreviation"]
        if not a:  # napr. ESPN "UTAH" / iný názov tímu: podľa mesta
            a = next((ab for nm, ab in names.items() if nm.startswith(norm(x.get("location", "")))), None)
        if a:
            abbr[x["abbreviation"]] = a
    def ab(a):  # ESPN nepoužíva rovnaké skratky všade (Utah: "UTAH" v zozname tímov, "UTA" vo výsledkoch)
        return abbr.get(a) or (a if a in ours else None)

    if len(abbr) != len(teams):
        info(f"ESPN tímy bez páru: {[x['displayName'] for x in et if x['abbreviation'] not in abbr]}")

    # ESPN zápasy podľa dňa (scoreboard), potom detail každého zápasu (presilovky)
    dates = sorted({sides[0][1]["date"] for sides in by_game.values()})
    def board(d):
        return d, get(f"{ESPN}/scoreboard?dates={d.replace('-', '')}&limit=50", f"espn_board_{d}",
                      keep=lambda b: all(e["competitions"][0]["status"]["type"]["name"] == "STATUS_FINAL"
                                         for e in b.get("events", [])))
    espn = {}
    with ThreadPoolExecutor(6) as ex:
        for d, b in ex.map(board, dates):
            for e in b.get("events", []):
                c = e["competitions"][0]
                if c["status"]["type"]["name"] != "STATUS_FINAL":
                    continue
                side = {x["homeAway"]: x for x in c["competitors"]}
                key = (d, ab(side["home"]["team"]["abbreviation"]), ab(side["away"]["team"]["abbreviation"]))
                espn[key] = (e["id"], side)

    games = []  # (gid, home_abbrev, home_game, away_abbrev, away_game, espn_id, side)
    missing = []
    for gid, sides in by_game.items():
        h = next(s for s in sides if s[1]["home"])
        a = next(s for s in sides if not s[1]["home"])
        hit = espn.get((h[1]["date"], h[0], a[0]))
        if not hit:
            missing.append(f"{h[1]['date']} {a[0]} @ {h[0]}: ESPN zápas nenašiel")
            continue
        games.append((gid, h[0], h[1], a[0], a[1], *hit))

    def summary(eid):
        return eid, get(f"{ESPN}/summary?event={eid}", f"espn_summary_{eid}")
    with ThreadPoolExecutor(6) as ex:
        summaries = dict(ex.map(summary, [g[5] for g in games]))

    fields = Counter()
    probs = defaultdict(list)
    sa_diff, espn_wrong, espn_known = [], [], Counter()
    for gid, ha, hg, aa, ag, eid, side in games:
        box = {ab(t["team"]["abbreviation"]): {s["name"]: s.get("displayValue") for s in t["statistics"]}
               for t in summaries[eid]["boxscore"]["teams"]}
        for me, g, opp, og in ((ha, hg, aa, ag), (aa, ag, ha, hg)):
            c = side["home" if g["home"] else "away"]
            oc = side["away" if g["home"] else "home"]
            periods = [int(l["value"]) for l in c.get("linescores", [])]
            operiods = [int(l["value"]) for l in oc.get("linescores", [])]
            so = len(periods) >= 5
            gf, ga = int(c["score"]), int(oc["score"])
            if so:  # ESPN, rovnako ako NHL tabuľka, pripisuje víťazovi nájazdov gól; štatistiky nie
                gf, ga = (gf - 1, ga) if c.get("winner") else (gf, ga - 1)
            res = "W" if c.get("winner") else "OTL" if len(periods) > 3 else "L"
            trN = sum(sum(periods[:p]) < sum(operiods[:p]) for p in (1, 2))
            stat = {x["name"]: x.get("displayValue") for x in c.get("statistics", [])}
            espn_vals = {
                "výsledok (V/PP/P)": res,
                "góly": (gf, ga),
                "obraty (prehrával po 1./2. tretine)": (trN, trN if res == "W" else 0),
                "presilové góly": int(box[me]["powerPlayGoals"]),
                "presilovky": int(box[me]["powerPlayOpportunities"]),
                "góly v oslabení (inkasované)": int(box[opp]["powerPlayGoals"]),
                "oslabenia": int(box[opp]["powerPlayOpportunities"]),
                "zákroky": int(stat["saves"]),
            }
            mine = {
                "výsledok (V/PP/P)": g["res"],
                "góly": (g["gf"], g["ga"]),
                "obraty (prehrával po 1./2. tretine)": (g["trN"], g["trW"]),
                "presilové góly": g["ppG"],
                "presilovky": g["ppO"],
                "góly v oslabení (inkasované)": g["pkGA"],
                "oslabenia": g["pkTS"],
                "zákroky": g["sv"],
            }
            for k in espn_vals:
                fields[k] += 1
                if espn_vals[k] != mine[k]:
                    if k == "zákroky" and pbp_saves(gid, me) == mine[k]:
                        espn_known[me] += mine[k] - espn_vals[k]
                        espn_wrong.append(f"{g['date']} {me} vs {opp}: findex {mine[k]}, ESPN {espn_vals[k]}, NHL play-by-play {mine[k]}")
                        continue
                    probs[k].append(f"{g['date']} {me} vs {opp}: findex {mine[k]}, ESPN {espn_vals[k]}")
            # strely na bránku: ESPN berie strely súpera, NHL strely na brankára (bez striel do prázdnej bránky)
            d = int(box[opp]["shotsTotal"]) - g["sa"]
            if d:
                sa_diff.append((gid, me, opp, g["date"], d))

    check("4a. ESPN: nájdené zápasy", missing, len(by_game))
    if espn_wrong:
        info(f"{len(espn_wrong)} zápasov, kde ESPN uvádza iné zákroky; záznam priebehu zápasu NHL (play-by-play) "
             f"potvrdzuje findex:")
        for x in espn_wrong:
            print(f"        {x}")
    for k in fields:
        check(f"4b. ESPN po zápasoch: {k}", probs[k], fields[k])
    # strely na brankára (findex) vs všetky strely súpera (ESPN): rozdiel musia byť góly do prázdnej bránky
    with ThreadPoolExecutor(6) as ex:
        eng = list(ex.map(lambda x: empty_net_goals(x[0], x[1]), sa_diff))
    p_sa = [f"{dt} {me} vs {opp}: rozdiel {d}, gólov do prázdnej bránky {e}"
            for (gid, me, opp, dt, d), e in zip(sa_diff, eng) if d != e]
    check("4c. Strely na brankára: rozdiel voči ESPN = góly do prázdnej bránky (NHL play-by-play)", p_sa,
          len(sa_diff), f"z {fields['zákroky']} tím-zápasov sa líšilo {len(sa_diff)}, ostatné sú rovnaké")

    # 5. súhrny tímov
    probs, n = [], 0
    by_abbr = {t["teamAbbrev"]: t for t in teams}
    def team_stats(x):
        return x, get(f"{ESPN}/teams/{x['id']}/statistics")
    with ThreadPoolExecutor(6) as ex:
        for x, st in ex.map(team_stats, [x for x in et if x["abbreviation"] in abbr]):
            t = by_abbr[abbr[x["abbreviation"]]]
            known = {"saves": espn_known[t["teamAbbrev"]]}  # chyby ESPN potvrdené play-by-play NHL
            vals = {s["name"]: s.get("value") for cat in st["results"]["stats"]["categories"] for s in cat["stats"]}
            for k, mine in (("games", len(t["games"])), ("powerPlayGoals", sum(g["ppG"] for g in t["games"])),
                            ("saves", sum(g["sv"] for g in t["games"]))):
                n += 1
                if vals.get(k) is None or int(vals[k]) + known.get(k, 0) != mine:
                    probs.append(f"{t['teamAbbrev']} {k}: findex {mine}, ESPN {vals.get(k)}"
                                 + (f" (z toho {known[k]} potvrdené chyby ESPN)" if known.get(k) else ""))
    check("5. ESPN súhrny tímov (zápasy, presilové góly, zákroky)", probs, n,
          "po odpočítaní chýb ESPN z 4b; ESPN súhrny sa môžu o pár hodín oneskoriť za zápasmi")


def pbp_saves(gid, team):
    """Zákroky tímu podľa záznamu priebehu zápasu NHL: strely súpera na bránku mimo nájazdov."""
    pbp = get(f"{NHL}/gamecenter/{gid}/play-by-play", f"nhl_pbp_{gid}")
    tid = next(t["id"] for t in (pbp["homeTeam"], pbp["awayTeam"]) if t["abbrev"] == team)
    return sum(p["typeDescKey"] == "shot-on-goal" and p["periodDescriptor"]["periodType"] != "SO"
               and p.get("details", {}).get("eventOwnerTeamId") != tid for p in pbp["plays"])


def empty_net_goals(gid, team):
    """Góly súpera do prázdnej bránky tímu (mimo nájazdov)."""
    pbp = get(f"{NHL}/gamecenter/{gid}/play-by-play", f"nhl_pbp_{gid}")
    tid = next(t["id"] for t in (pbp["homeTeam"], pbp["awayTeam"]) if t["abbrev"] == team)
    return sum(p["typeDescKey"] == "goal" and p["periodDescriptor"]["periodType"] != "SO"
               and p.get("details", {}).get("eventOwnerTeamId") != tid
               and not p.get("details", {}).get("goalieInNetId") for p in pbp["plays"])


# ---------------------------------------------------------------- 6. výpočet

def independent_findex(teams, n):
    """Vlastný, nezávislý prepočet: poradie v každej štatistike, priemer = skóre."""
    rows = []
    for t in teams:
        gs = t["games"][-n:] if n else t["games"]
        s = {f: sum(g[f] for g in gs) for f in ("ppG", "ppO", "pkGA", "pkTS", "trW", "trN", "sv", "sa")}
        rows.append({"id": t["teamId"], "ppPct": s["ppG"] / s["ppO"] if s["ppO"] else None,
                     "pkPct": 1 - s["pkGA"] / s["pkTS"] if s["pkTS"] else None,
                     "trailWinPct": s["trW"] / s["trN"] if s["trN"] else None,
                     "svPct": s["sv"] / s["sa"] if s["sa"] else None})
    for k in STATS:
        valid = sorted((r for r in rows if r[k] is not None), key=lambda r: -r[k])
        for i, r in enumerate(valid):
            r["r_" + k] = i + 1
        for r in rows:
            r.setdefault("r_" + k, len(valid) + 1)
    return {r["id"]: (sum(r["r_" + k] for k in STATS) / 4, {k: r["r_" + k] for k in STATS}, {k: r[k] for k in STATS})
            for r in rows}


JS_RUNNER = r"""
const fs = require("fs");
const [html, dataFile] = process.argv.slice(2);
const src = fs.readFileSync(html, "utf8");
const pick = (re) => { const m = src.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const code = [
  pick(/const STAT_DEFS = \[[\s\S]*?\];/),
  pick(/function windowStats[\s\S]*?\r?\n  }\r?\n/),
  pick(/function activeStats[\s\S]*?\r?\n  }\r?\n/),
  pick(/function computeFIndex[\s\S]*?\r?\n  }\r?\n/),
].join("\n") + "\nglobalThis.STAT_DEFS = STAT_DEFS; globalThis.computeFIndex = computeFIndex;";
const document = { getElementById: () => ({ checked: true }) };
let rawTeams = JSON.parse(fs.readFileSync(dataFile, "utf8")).teams;
eval(code);
const out = {};
for (const n of [0, 5, 10, 15]) {
  out[n] = computeFIndex(n).map(t => ({ id: t.teamId, rank: t.findexRank, score: t.findexScore,
    ranks: Object.fromEntries(STAT_DEFS.map(s => [s.key, t[`_r_${s.key}`]])) }));
}
console.log(JSON.stringify(out));
"""


def check_calc(base, data):
    teams = data["teams"]
    probs, n = [], 0
    for t in teams:  # súhrny v /api/data = súčty zo zápasov
        mine = independent_findex([t], 0)[t["teamId"]][2]
        for k in STATS:
            n += 1
            if (mine[k] is None) != (t[k] is None) or mine[k] is not None and abs(mine[k] - t[k]) > 1e-9:
                probs.append(f"{t['teamAbbrev']} {k}: /api/data {t[k]}, zo zápasov {mine[k]}")
    check("6a. Sezónne percentá v /api/data = súčty zo zápasov", probs, n)

    api = {w: get(f"{base}/api/findex?n={w}")["teams"] for w in (0, 5, 10, 15)}
    probs, n = [], 0
    for w in (0, 5, 10, 15):
        ind = independent_findex(teams, w)
        for row in api[w]:
            n += 1
            score, ranks, vals = ind[row["teamId"]]
            if abs(score - row["findexScore"]) > 1e-3 or ranks != row["ranks"]:
                probs.append(f"n={w} {row['teamAbbrev']}: API skóre {row['findexScore']} {row['ranks']}, "
                             f"prepočet {score:.4f} {ranks}")
    check("6b. /api/findex vs nezávislý prepočet (okná 0/5/10/15)", probs, n)

    with tempfile.TemporaryDirectory() as d:
        runner, dfile = os.path.join(d, "run.js"), os.path.join(d, "data.json")
        with open(runner, "w", encoding="utf-8") as f:
            f.write(JS_RUNNER)
        with open(dfile, "w", encoding="utf-8") as f:
            json.dump(data, f)
        try:
            out = subprocess.run(["node", runner, os.path.join(ROOT, "templates", "index.html"), dfile],
                                 capture_output=True, text=True, encoding="utf-8", check=True).stdout
        except (OSError, subprocess.CalledProcessError) as e:
            results.append(("6c. JavaScript stránky vs /api/findex", None, f"preskočené: {e}"))
            info(f"6c preskočené (treba Node.js): {e} {getattr(e, 'stderr', '')[:300]}")
            return
    js = json.loads(out)
    probs, n = [], 0
    for w in (0, 5, 10, 15):
        jsby = {r["id"]: r for r in js[str(w)]}
        for row in api[w]:
            n += 1
            j = jsby[row["teamId"]]
            if j["rank"] != row["findexRank"] or abs(j["score"] - row["findexScore"]) > 1e-3 or j["ranks"] != row["ranks"]:
                probs.append(f"n={w} {row['teamAbbrev']}: stránka #{j['rank']} {j['score']:.4f}, "
                             f"API #{row['findexRank']} {row['findexScore']}")
    check("6c. JavaScript stránky vs /api/findex (poradie, skóre)", probs, n)


# ---------------------------------------------------------------- 7. história

def check_history():
    seasons = {str(s["id"]): s for s in get(f"{NHL}/standings-season")["seasons"]}
    probs, n = [], 0
    for fn in sorted(os.listdir(os.path.join(ROOT, "history"))):
        season = fn[:8]
        with open(os.path.join(ROOT, "history", fn), encoding="utf-8") as f:
            teams = json.load(f)["teams"]
        end = seasons[season]["standingsEnd"]
        st = {t["teamAbbrev"]["default"]: t for t in get(f"{NHL}/standings/{end}", f"nhl_standings_{end}")["standings"]}
        p = compare_standings(teams, st)
        n += len(teams) * 9
        probs += [f"{season} {x}" for x in p]
        info(f"história {season}: {len(teams)} tímov, {sum(len(t['games']) for t in teams) // 2} zápasov, "
             f"{len(p)} rozdielov voči tabuľke NHL")
    check("7. Uzavreté sezóny vs konečné tabuľky NHL", probs, n)


def main():
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5000").rstrip("/")
    data = requests.get(f"{base}/api/data", timeout=60).json()
    teams, season = data["teams"], str(data["season"])
    print(f"findex {base} · sezóna {season} · aktualizované {data['updated']}\n")
    by_game = check_internal(teams)
    check_nhl(teams, season)
    check_espn(teams, by_game, season)
    check_calc(base, data)
    check_history()
    failed = [r for r in results if r[1] is False]
    print(f"\n{len(results) - len(failed)}/{len(results)} kontrol prešlo")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

# F Index — Setup Guide

## Directory Structure
```
/opt/findex/
├── app.py
├── fetcher.py
├── requirements.txt
├── data/             # auto-created, stores cache.json
└── templates/
    └── index.html
```

## 1. Install dependencies
```bash
pip install -r requirements.txt
```

## 2. Initial data fetch
```bash
python fetcher.py
```

## 3. Run the web app (dev mode)
```bash
python app.py
# Visit: http://localhost:5000
```

## 4. Run as systemd service (production)

Copy files:
```bash
sudo mkdir -p /opt/findex/templates /opt/findex/data
sudo useradd -r -s /bin/false findex
sudo cp app.py fetcher.py requirements.txt /opt/findex/
sudo cp templates/index.html /opt/findex/templates/
sudo chown -R findex:findex /opt/findex
sudo pip install -r /opt/findex/requirements.txt
```

Install services:
```bash
sudo cp findex-web.service /etc/systemd/system/
sudo cp findex-fetcher.service /etc/systemd/system/
sudo cp findex-fetcher.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now findex-web.service
sudo systemctl enable --now findex-fetcher.timer
```

## 5. Debug / Check cache
```bash
# View raw cache
cat /opt/findex/data/cache.json | python -m json.tool | head -100

# Manual fetch (force)
python fetcher.py

# App logs
sudo journalctl -u findex-web -f

# Fetcher logs
sudo journalctl -u findex-fetcher -f
```

## API Calls Made
Per-game rows (`isGame=true`, one row per team-game) so the UI can compute any window:
- `api.nhle.com/stats/rest/en/team/summary` — date, opponent, result, GF/GA
- `api.nhle.com/stats/rest/en/team/powerplay` — PP goals / opportunities
- `api.nhle.com/stats/rest/en/team/penaltykill` — PP goals against / times shorthanded
- `api.nhle.com/stats/rest/en/team/leadingtrailing` — wins / games when trailing after P1, P2
- `api.nhle.com/stats/rest/en/goalie/summary` — saves / shots against per team-game

Injuries page (`/injuries`, written to `data/injuries.json`):
- `site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries` — current injury list
- `capwages.com/teams/<slug>` — cap hits + IR/LTIR status from the page's `__NEXT_DATA__`
  JSON; re-scraped at most every 6 h (`data/capwages.json`).

## Last N games
The F-Index page has a Season / Last 15 / 10 / 5 switch (also `/?n=5`). All windows are
computed in the browser from each team's per-game rows; season totals match the NHL aggregates.

## F-Index API (server-side, same numbers as the page)
`findex_calc.py` is a 1:1 port of the page's `windowStats` / `computeFIndex` / Δ / sparkline logic.
- `GET /api/findex?n=0|5|10|15&stats=pp,pk,sv,tr&asof=YYYY-MM-DD&season=20242025`
  teams in F-Index order: rank, score, stat values + ranks, `delta` (Δ like the page), `spark`
  (rank over the last 10 games), `trend` (ranks gained per game), `form` for the last 5/10/15
  games (W/OTL/L, 2-1-0 points, goals, home/away split), plus `movers`. `asof` uses only games
  played before that day.
- `GET /api/findex/movers?n=&asof=&season=` biggest risers / fallers (top 5).
- `GET /api/findex/timeline?season=` compact snapshot before every game day, windows 0/5/10/15
  (~4.7 MB per season, cached in memory).
Past seasons: `python fetcher.py --season 20242025` writes `data/history/20242025.json`.

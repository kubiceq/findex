# F-Index

Rebríček tímov NHL podľa štyroch vecí, ktoré rozhodujú tesné zápasy:

| Stĺpec | Čo meria | Skratka |
|---|---|---|
| **Presilovky** | koľko presiloviek tím premení na gól | PP% |
| **Oslabenia** | koľko oslabení tím ubráni bez gólu | PK% |
| **Obraty** | ako často tím vyhrá, keď po 1. alebo 2. tretine prehráva | Trail W% |
| **Brankári** | koľko striel na bránu chytia brankári tímu | SV% |

V každom stĺpci sa tímy zoradia od najlepšieho (1.) po najhoršieho. **F-Index skóre** je priemer týchto poradí:
čím nižšie, tým lepšie. Dá sa počítať za celú sezónu alebo za posledných 15, 10 či 5 zápasov.

Ďalšie stránky:
- **Tabuľka bez predĺžení**: tabuľka NHL, v ktorej je zápas nerozhodnutý po 60 minútach remízou (1 bod pre oba tímy).
- **Zranení**: koľko zranených hráčov má každý tím a koľko z platového stropu na nich sedí.
- **Brankári**: všetci brankári tímu a ich posledné štarty.

## Zdroje dát

| Zdroj | Na čo | Cena |
|---|---|---|
| NHL API (`api-web.nhle.com`) | všetky štatistiky, tabuľka, brankári | zadarmo, bez kľúča |
| ESPN (`site.api.espn.com`) | zoznam zranených | zadarmo, bez kľúča |
| CapWages (`capwages.com`) | platy (cap hit), IR/LTIR | zadarmo; čítajú sa dáta z ich webu, takže sa to môže pokaziť, keď web zmenia |

`fetcher.py` sťahuje dáta každé 2 hodiny (CapWages najviac raz za 6 h) do priečinka `data/`.
Pre F-Index zoberie rozpis zápasov všetkých tímov a pri každom odohranom zápase jeho detail
(presilovky, góly po tretinách, zákroky brankárov). Detaily sa ukladajú do `data/games_<sezóna>.json`,
takže pri ďalšom behu sa sťahujú iba nové zápasy. Prvý beh trvá pár minút.

## Ako spustiť

### Na serveri (odporúčané)

Na akomkoľvek Linuxe stačí jeden príkaz:

```bash
curl -fsSL https://raw.githubusercontent.com/kubiceq/findex/main/deploy.sh | bash
```

Skript:
1. nainštaluje Docker, ak chýba (potom sa treba odhlásiť, prihlásiť a príkaz spustiť znova),
2. vytvorí priečinok `~/findex` a stiahne doň `docker-compose.yml`,
3. spustí findex a Watchtower.

Findex potom beží na `http://<ip-servera>:8146`. Dáta sa stiahnu pri prvom štarte, trvá to asi minútu.
Ten istý príkaz slúži aj na aktualizáciu alebo opravu inštalácie.

Bez skriptu, ručne:
```bash
mkdir -p ~/findex/data && cd ~/findex
curl -fsSLO https://raw.githubusercontent.com/kubiceq/findex/main/docker-compose.yml
docker compose up -d
```

### Ako sa nasadzujú nové verzie

```
git push do main  →  GitHub Actions zostaví image ghcr.io/kubiceq/findex:latest
                  →  Watchtower na serveri ho do 5 minút stiahne a findex reštartuje
```

Na serveri nie je kód, iba `docker-compose.yml` a priečinok `data/`. Nič sa nekopíruje ručne:
stačí pushnúť do `main`. Presun na iný server = spustiť inštalačný príkaz tam a starý vypnúť.

Užitočné príkazy (v `~/findex`):
```bash
docker compose logs -f findex                  # logy
docker compose exec findex python fetcher.py   # stiahnuť dáta hneď
docker compose pull && docker compose up -d    # nová verzia hneď, bez čakania na Watchtower
docker compose down                            # vypnúť
```

### Na PC (vývoj, bez Dockera)

```bash
git clone https://github.com/kubiceq/findex.git && cd findex
pip install -r requirements.txt
python fetcher.py      # stiahne dáta do data/
python app.py          # http://localhost:5000
```

Uzavreté sezóny sú uložené v gite v priečinku `history/` (sú súčasťou image).
Pridanie novej: `python fetcher.py --season 20262027`, potom commit a push.

## Kontrola dát

```bash
python tests/verify_data.py                          # lokálny findex
python tests/verify_data.py http://192.168.0.89:8146  # server
```

Porovná dáta F-Indexu s verejnými zdrojmi a skončí chybou, ak niečo nesedí:
- oficiálna tabuľka NHL (zápasy, výhry, prehry, góly, doma/vonku), aj pre všetky uzavreté sezóny,
- ESPN zápas po zápase (iný poskytovateľ): výsledok, skóre po tretinách, presilovky, oslabenia, zákroky,
- záznam priebehu zápasov NHL (play-by-play) tam, kde sa NHL a ESPN líšia,
- výpočet F-Indexu: nezávislý prepočet aj JavaScript zo stránky (treba Node.js) proti `/api/findex`.

Známe rozdiely, ktoré nie sú chyba:
- **Nájazdy:** tabuľka NHL aj skóre ESPN pripisujú víťazovi nájazdov gól navyše, štatistiky zápasov nie.
- **Strely:** ESPN počíta aj strely do prázdnej bránky, NHL ich brankárovi nepočíta.
- **Zákroky:** ESPN má v niekoľkých zápasoch o 1 zákrok menej, play-by-play NHL potvrdzuje findex.

## API (rovnaké čísla ako na stránke)

`findex_calc.py` počíta F-Index na serveri presne ako stránka.
- `GET /api/findex?n=0|5|10|15&stats=pp,pk,sv,tr&asof=YYYY-MM-DD&season=20242025`:
  tímy v poradí F-Indexu, skóre, hodnoty a poradia štatistík, `delta` (posun), `spark` (poradie
  za posledných 10 zápasov), `trend`, `form` (výsledky za posledných 5/10/15 zápasov) a `movers`.
  `asof` použije iba zápasy odohrané pred týmto dňom.
- `GET /api/findex/movers?n=&asof=&season=`: 5 tímov s najväčším zlepšením a prepadom.
- `GET /api/findex/timeline?season=`: stav pred každým hracím dňom sezóny pre obdobia 0/5/10/15.
- `GET /api/data`, `/api/standings?season=`, `/api/goalies?team=&season=`, `/api/injuries`, `/api/seasons`.

# efootball

```
  +------------------------+
  |   11      9       7    |    THE CALL-UP
  |       8   10    6      |    a player pool goes in;
  |   3    5     4     2   |    11 starters, 11 subs and a wildcard come out
  +-----------[1]----------+
```

This repo picks a national-team squad for every country in eFootball (Konami's football video game) from a hand-kept player pool, adds real jersey numbers, and publishes the squads as the site The Call-Up at https://wkaiz.github.io/efootball/.

## Quick start

```bash
conda create -n pes python=3.11 -y && conda activate pes
pip install -r requirements.txt && python -m playwright install chromium
./run_workflow.sh <country>                 # scrape, fill and draft one nation, e.g. france (minutes; uses the network)
python3 scripts/draft_gameplan.py <country> # redraft from the data already in pes.db (offline)
python3 -m http.server -d docs 8000         # preview the site at http://localhost:8000
```

`run_workflow.sh` activates the `pes` env itself. It also takes a group name (`backup`) or no argument (every nation), plus `--refetch`, `--rescrape` and `--lineup-only`; see the [reference](reference/workflow.md#running-locally).

## How it fits together

- `players/<country>.csv` is a nation's player pool. You add its special cards by hand; the workflow keeps the Standard ones. `squads/<country>.txt` has the drafted squads, which the scripts generate.
- `players/_reserve.csv` holds cards of players no national team has called up yet. When one appears in a nation's latest ESPN squad, the workflow moves the card into that nation's file ([rules](reference/workflow.md#reserve-list)).
- Groups follow the FIFA men's ranking in `data/ranking.json`: `contender` (1–20), `challenger` (21–50), `backup` (51–100), `reserve` (101+).
- The FIFA ranking workflow checks the official men's ranking page once a day. After a new snapshot appears, it updates `data/ranking.json` and runs `./run_workflow.sh <nation>` for each nation whose group changed.
- Local runs and the hourly matchday job both update squads and jersey numbers. Pull before a local run, then commit its results to `main`.
- On every push to `main`, GitHub Actions (`.github/workflows/site.yml`) runs `scripts/efootball_build.py`. It rebuilds the JSON in `docs/`, fetches player photos and card art, and commits them back, and GitHub Pages serves `docs/`.
- Every hour, `.github/workflows/matchday.yml` keeps each nation's latest and upcoming ESPN matches in `cache/espn_schedule.jsonl` (a full refresh once a week) and runs `./run_workflow.sh --refetch` for each nation whose match ended at least 3 hours ago, records its next match, commits, and rebuilds the site. Local runs fetch a nation's latest squad from ESPN only after a newer match has been played. Pull before running the workflow locally, since the job commits `pes.db`.
- File formats, the Standard-card auto-fill, card matching, environment variables and the script list are in [reference/workflow.md](reference/workflow.md). Draft rules are in [reference/draft_gameplan_rules.txt](reference/draft_gameplan_rules.txt).

## Still to do

- [ ] Add special cards (Epic, BigTime, Showtime, Highlight) to `players/<country>.csv` by hand, or to `players/_reserve.csv` if the player has not been called up by a nation yet. The workflow adds, updates and removes Standard rows, and removes Highlight rows of players who left the club on the card ([rules](reference/workflow.md#highlight-cards-of-players-who-moved)).
- [ ] Check the special-card art picks still marked `"status": "likely"` in `data/card_cache.json` (9 as of 2026-12-03). Change each correct one to `"confirmed"`.
- [ ] When a lookup can't match a player, add the name to `data/card_names.json` (players-file name → pesdb.net name). For a wrong Transfermarkt id, add an override to `data/overrides.json`. Review auto-learned entries in `data/club_aliases.json`.
- [ ] If Transfermarkt shows a bot check, rerun with `TRANSFERMARKT_INTERACTIVE=1` and pass the check in the browser window that opens.
- [ ] Optional: the `JINA_API_KEY` repo secret is not set (add it under GitHub → Settings → Secrets and variables → Actions; get a key from https://jina.ai). CI already reaches Transfermarkt through a Cloudflare WARP proxy. The key only turns on the r.jina.ai fallback.

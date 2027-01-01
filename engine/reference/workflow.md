# efootball reference

Details behind the [README](../../.github/README.md). The Standard-card rules are in [standard_autofill.md](standard_autofill.md), the draft rules in [draft_gameplan_rules.txt](draft_gameplan_rules.txt).

## Repo layout

`run_workflow.sh`, `players/`, `squads/`, `docs/` and `engine/` are at the repo root. Elsewhere in this reference, paths such as `scripts/`, `data/`, `cache/` and `pes.db` are inside `engine/`. Commands are run from the top folder.

```
players/<country>.csv        a nation's player pool (special cards by hand, Standard cards by the workflow)
players/_reserve.csv         cards of players no nation has called up yet (by hand)
squads/<country>.txt         a nation's drafted squads (generated)
docs/                        static site: index.html, squads.json, players.json, history.json, cards.json (card details), icons/ (efHUB and Transfermarkt logos for the player page links)
.github/README.md            the README GitHub shows on the repo page
.github/workflows/           site.yml (build and manager refresh on push to main), matchday.yml (hourly: ESPN schedule, refetch nations whose match ended or group changed), ranking.yml (on FIFA's release dates: FIFA ranking), national-caps.yml (monthly: captains and senior caps), retired-cards.yml (monthly: special cards of retired players), transfer-window.yml (daily in transfer windows: moved Highlight cards), tm-probe.yml (diagnostic)
run_workflow.sh              local workflow wrapper
engine/                      everything below:
  scripts/                     command-line entry points and site build
    standard/                  Standard-card sync and search behind fill_standard.py
  jersey_fetch/                ESPN lineup + Transfermarkt jersey scraping
  gameplan/                    draft builder (lineup, formation, jerseys, squads, rendering, slot comparison)
  common/                      nations and groups, the players and squad file formats, workflow lock, pes.db schema and paths
  tests/                       unittest suite (synthetic rosters, temporary databases)
  reference/                   this reference (workflow.md), the Standard auto-fill (standard_autofill.md) and the draft rules (draft_gameplan_rules.txt)
  data/                        JSON kept out of pes.db (all committed):
    ranking.json               FIFA ranking snapshot: the list of nations and the group of each
    card_cache.json            card image ids per player row (also written by CI)
    img_cache.json             Legacy FotMob photo IDs
    tm_img_cache.json          Transfermarkt photo URLs (written by CI)
    site_clubs.json            club on each special card and current club of each player, for the site's Players page (written by CI)
    card_details.json          stats, skills, boosters and body of each card read so far, from efHUB (also written by CI)
    transfer_windows.json      transfer windows of the top five leagues (written by transfer-window.yml)
    builds.csv                 builds of the special cards in the players files, one row per time vearwu shows one; rows without a video were added by hand
    overrides.json             hand-edited Transfermarkt id overrides for the site build, and for reserve-list cards (_reserve)
    card_names.json            hand-edited players-file name -> pesdb name
    club_aliases.json          made-up eFootball club names -> real clubs (auto-learned, reviewed)
    fifa_codes.json            Transfermarkt country id -> FIFA association code, for transfer deadlines
    defensive_presets.json     slots and pitch coordinates of the 15 default formations, for the defensive formations
    manager_cards.json         manager cards read from efHUB, null for an id already checked that is not used (also written by CI)
    manager_releases.json      hand-edited release dates of manager cards that are not in the game yet
    manager_cards_refresh.json week of the last check for new manager cards (also written by CI)
    squad_history_baseline.json.gz   dated squad and players-file versions from before the history reset
  pes.db                       SQLite with the drafting data only: players, jersey history, game_data
  cache/                       scraper caches (scripts/cachedb.py), one JSON-lines file per kind, sorted by key
                               (writes append under cache/.lock; at exit each process re-reads the file and
                               merges only its own puts and deletes, so parallel processes never drop each other's entries):
    pesdb_list.jsonl           pesdb Standard lists and name searches (until the next game update or Thursday; not committed)
    pesdb_version.jsonl        game data versions and dates from pesdb's Updates page
    efhub.jsonl                efHUB two-decimal ratings, positions, club and player fingerprint by card id
    standard_tm.jsonl          Transfermarkt id/number results by card id (an unidentified card for 14 days)
    tm_club.jsonl              Transfermarkt player's current club, profile and recent transfers
    tm_nation.jsonl            each nation's senior-team id on Transfermarkt
    tm_roster.jsonl            Transfermarkt national-team squad pages, one per nation and season
    tm_career.jsonl            players' national-team careers (Transfermarkt's JSON API)
    tm_quick.jsonl             Transfermarkt quick-search results by term (14 days)
    tm_club_search.jsonl, tm_squad.jsonl   Transfermarkt club search results and club squad pages
    club_alias_candidate.jsonl votes for club aliases not yet saved to club_aliases.json
    espn_lineup.jsonl          each nation's latest ESPN match and squad (reused until a newer match has been played)
    espn_schedule.jsonl        each nation's ESPN team id, latest played match and scheduled matches (matchday.yml)
    matchday.jsonl             event id and date of the last match each nation was refetched for (matchday.yml)
    standard_pending.jsonl     unfinished auto-fill searches, resumed on the next run
    highlight_club.jsonl       club on each Highlight card, club at a card's release, club names and transfer windows
    reserve.jsonl              pesdb card and Transfermarkt player of reserve-list cards, and birth dates of ESPN players compared with them
```

Groups follow the FIFA men's ranking: `contender` (1-20), `challenger` (21-50), `backup` (51-100), `reserve` (101+). Slugs follow FIFA labels (`cabo-verde`, `korea-republic`); scripts take a bare slug such as `france`. A nation's group is only recorded in `data/ranking.json`, so a nation that changes group keeps its files where they are.

`scripts/history_files.py` is the only place that knows the paths and formats used before December 2026 (`nations/<group>/<country>/...`). The site build reads those files from git history for the dates on the site.

A players file may have no rows: the workflow still searches the nation's Standard cards and adds the ones it can use, and the squad stays `VACANT` if there are none. The website overview leaves a nation out until all 11 starters are available.

## File formats

The players files are CSV with a header row; the squads are text tables. Values in a players file are separated by a comma and a space, and positions inside one column by spaces.

### `players/<country>.csv`

One row per player and main position; a player may have several rows for different positions.

```
name, position, rating, recent, card, proficient, semiproficient
Pelé, CF, 99.81, false, Epic, CF SS, AMF
Hugo Souza, GK, 95.20, true, Highlight, GK,
```

- `position`: `GK, CB, LB, RB, LWB, RWB, DMF, CMF, AMF, LMF, RMF, LWF, RWF, SS, CF`.
- `recent`: `true` if the player is in the latest national-team squad. Every workflow run rewrites it from ESPN's latest match (see [Recent flags](#recent-flags)).
- `card`: `Epic`, `BigTime`, `Showtime`, `Highlight`, or `Standard`.
- `semiproficient` may be empty, and the last comma may be left off.

Rows can be typed in any order and loosely: `recent` may be left out (it counts as `false`), spacing and case do not matter, and the older form `Pelé, CF, 99.81, False, Epic, [CF, SS], [AMF]` is accepted. The next write puts the file back into the tidy form above: special cards first, then Standard, each by position and rating. VS Code does it on save with the Run on Save extension (`scripts/sort_players.py`). A row that cannot be read stops the run with the file name, line number and reason, and the file is left alone. `common/playerfile.py` is the only reader and writer.

### `players/_reserve.csv`

The [reserve list](#reserve-list): the same columns without `recent`, because these players are in no national squad.

```
name, position, rating, card, proficient, semiproficient
Archie Gray, CB, 93.47, Highlight, CMF DMF CB RB, AMF
```

### `squads/<country>.txt`

Drafted by `scripts/draft_gameplan.py`; do not edit it by hand. Contender nations get four squads, challenger nations three, backup nations two and reserve nations one; later squads exclude cards already used. An empty place says `VACANT`.

```
FIRST SQUAD ═══════════════════════════════════════════════════════════════════════════

  MANAGER    Mikel Arteta
  PLAYSTYLE  Overload 90
  CAPTAIN    Ronaldinho
  LINK-UP    Breakthrough Pass C: Ronaldinho → Adriano

  STARTERS                                  │  SUBSTITUTES
  SLOT  PLAYER            POS  RATING  NO.  │  SLOT  PLAYER            POS  RATING  NO.
  CF    Adriano           CF    98.68  #9   │  CF    Romário           CF    98.28  #19
  LWF   Ronaldinho        LWF   99.95  #10  │  LWF   VACANT

  WILDCARD
  WILD  Bebeto            CF    97.56  #16
```

The lines above the starters are the squad's [manager](#squad-managers), the manager's best playstyle with its proficiency, the captain, and one line per Link-Up Play of the manager (center piece → key man). An end that no starter fills says `none`, so a Link-Up Play is active only when both ends name a player. `scripts/squad_managers.py` writes them, only for squads whose starters are the published ones; a redraft keeps the old lines until then.

`common/squadfile.py` formats and parses the file. The formation, selection and numbering rules are in [draft_gameplan_rules.txt](draft_gameplan_rules.txt).

## Site pipeline

`.github/workflows/site.yml` runs on every push to `main` (and on manual dispatch):

1. `scripts/efootball_build.py` reads every nation's players and squad files plus `pes.db`, derives squad history from git, and writes `docs/squads.json`, `docs/players.json`, `docs/history.json` and `docs/cards.json`.
2. It resolves Transfermarkt photos and card images within a budget per run, and caches the results under `data/`. Existing FotMob photo IDs can still supply a portrait when Transfermarkt has none.
3. It refreshes card details, then pushes the site and card updates together in one commit to `main`. GitHub Pages serves `docs/`.

When the root commit includes the `eFootball-History-Baseline: 1` trailer, the build reads the original `docs/history.json` from that commit. It preserves those card snapshots and adds changes from the current Git history. Keep the root commit available in build checkouts. The build uses `data/squad_history_baseline.json.gz` for dated squad and player-file versions captured before the reset. It combines those exact source versions with newer Git changes to calculate tenure and former-player details.

### Formation card artwork

The formation view and every card grid except the Players page load eFHUB's landscape mini card for each player directly from the image CDN. `PESDB_MINI_CARDS` in `docs/index.html` lists the card ids whose mini card is blank or missing on eFHUB; those load PESDB's mini card (`https://pesdb.net/assets/img/card/c<id>.png`). If a mini card fails to load, the full card artwork is cropped to fit. No card images are stored in the repo.

### Defensive formations

The site build checks 15 [default formation layouts](https://thewinningxi.com/en/link-up-play/) for each complete starting XI. It requires full position proficiency for every starter and ranks valid mappings by defensive Link-Ups for the manager being considered, then by the number of changed positions. Each preset uses a fixed attacking-slot mapping. When a preset has one DMF, the midfielder who steps up keeps their own side and the AMF takes the other. Proficiency is checked after mapping, and unsuitable presets are skipped. For a 4-2-1-3 attacking base, a winger manually moved to LMF or RMF keeps their original winger slot for defensive mapping and change counts. When both wide starters are midfielders, the attacking base is 4-2-3-1. Preset mappings beyond the observed examples are inferred from the starting and target slots.

### Squad managers

Each squad page shows a manager recommendation based on the published starters and their assigned slots. The selector ranks manager cards by their Link-Up Plays: 1 when starters fill both ends, 0.5 when they fill one, so 1.5 beats 1. On equal totals, more complete Link-Up Plays win, then the highest proficiency among the preferred team playstyles. Equal proficiencies favor Quick Counter, Overload, Possession Game, Long Ball Counter, Long Ball, then Out Wide. Both roles of a Link-Up need different starters with the required card playstyle and slot. A Diagonal Long Pass between two wide players must cross the pitch: LWF with RB, RWF with LB.

Attacking Link-Ups are checked in the attacking formation. For every manager with a defensive Link-Up (such as 2-Man Press), the best [defensive formation](#defensive-formations) for the squad is worked out first. If it fills both ends, the Link-Up counts 1 in the ranking above, with no other priority; otherwise it counts nothing and the manager is ranked on the attacking Link-Ups alone.

The page reports starter playstyles still pending, so recommendations can improve as more card data comes in.

When the recommendations are refreshed:

- **Locally.** After drafting, `./run_workflow.sh` refreshes managers, starter card details and formations for the nations it ran, and nothing else. The recommendation is based on the squad in `docs/squads.json`, so after each draft `efootball_build.py --nations <nation>` first puts the new squads of that nation there. The terminal then lists the squad changes, followed by changes of manager, playstyle, captain or Link-Up Plays. The manager catalog is checked once, before the first nation. `players.json` and `history.json` are left for the site workflow on GitHub. `--lineup-only` skips this. To refresh by hand, run `python engine/scripts/squad_managers.py --refresh 85 --starter-details 85 [<nation> ...]`; without a nation it covers all of them.
- **On GitHub.** After a push to `main` or a manual run, the site workflow reads missing starter card details and updates the recommendations. Matchday jobs start the site workflow after processing all due nations.

Where the data comes from:

- **Manager cards** are kept in `data/manager_cards.json`, including those already checked. efHUB's manager sitemap is checked on the first run after the Thursday cache cutoff, and the week is saved in `data/manager_cards_refresh.json`; the site workflow commits both. Only card IDs from the Link-Up era are checked, starting at the [Inter Milan José Mourinho card](https://efhub.com/managers/17601044514701).
- **Managers not in the game yet.** efHUB can list a manager before the game has it. `data/manager_releases.json` maps such a card id to the Thursday it arrives (hand-edited); until that week's cutoff it is not recommended.
- **Starter playstyles** are kept in `data/card_details.json`. Like the manager cards, they are read in batches.
- **The first bulk import** used exact card IDs from [The Winning XI's December 24, 2026 snapshot](https://thewinningxi.com/en/scout/). Reimport a downloaded card bundle with `python engine/scripts/import_starter_details.py <bundle>`. If no build gives the saved rating, imported special cards with progression points show a labeled default build.

### Squad captains and match stats

The manager refresh publishes the caps-based captain and left/right placement for the attacking formation. Player details opened from a squad apply the selected Team Playstyle proficiency before named manager and unconditional player boosters. [Manager stat mechanics](https://efootballexplained.com/playing-styles/manager-team-playstyle-proficiency/)

The captain is the starter Transfermarkt marks as the captain of the national team (the red C next to the nation in the "National team career" table of the player's profile). The data also keeps the marker of some former captains; the website does not show it, and it does not count. In a squad without that player, it is the starter with the most senior caps for the nation; the older player wins a tie, and a squad without a capped starter has no captain. Transfermarkt's record of the player (`cache/tm_career.jsonl`) is the only source. Youth and Olympic teams do not count. A starter whose record has not been read yet is left out.

`national-caps.yml` runs `scripts/refresh_national_caps.py` on the 20th of each month at 18:50 UTC. It reads the record of every starter again, about 1.4 seconds each, and then starts `site.yml`, which picks the captains and writes them to the site and the squad files. `run_workflow.sh` reads only the missing records of each nation after its draft.

### Player search

The Players page filters by main position (`pos` in the address), proficient positions (`alt`, without the main one) and semi-proficient positions (`semi`). A card must have every position picked under `alt` and `semi`. Several main positions or card types find cards with any of them, and different filters must all fit. The Skill filter (`skill`) lists the skills found only on Epic, BigTime and Showtime cards, such as Phenomenal Finishing. The page works the list out from `docs/cards.json`, so new ones appear without a change, and puts the skills most cards have first. A card must have every skill picked. Only one club and one nation can be picked at a time. Cards of the [reserve list](#reserve-list) are found too, under the nation on the card.

### Clubs

The Players page filters by the club on the card:

- Standard cards have it in `cache/efhub.jsonl`.
- For players with an Epic, BigTime or Showtime card, and special cards of players without a current club, the build reads one efHUB page per player, which names the club of each of the player's cards (kept in `data/site_clubs.json`, `cards`). Other Highlight cards are taken to be at the player's current club, except on the reserve list, where every card is checked.
- A Standard card with no club, or a national team in its place, uses the player's current Transfermarkt club (`players`): 100 players per request, new ones first, then those not checked for `EFOOTBALL_SITE_CLUB_TTL_DAYS`.
- A BigTime card with no club, or a national team in its place, uses the club the player was at on the date of its pack, which is the date printed on the image (`past`). Some rows typed BigTime are Epic cards without a date on the image; their pack names the year. An Epic row uses its pack only if the player has no club now, and the current club otherwise. pesdb names the pack with a year, season or day ("Netherlands 1988", "Chelsea B 16-17"). A year means the middle of June and a season the turn of the year. A day is compared with Transfermarkt's transfer dates as it is: Rodri's "Big Time Spain 19 Jul '26" is a Manchester City card, because he joined Barcelona on 18 August 2026.
- A Showtime or Highlight card with no club, or a national team in its place, uses the club the player was at when the card was released (`released`, found once per card like the [national-team cards](#highlight-cards-of-players-who-moved) of the Highlight check). So does a BigTime card whose pack has no date. If the player had no club then, the pack decides. Until a card has been looked up, it shows the current club.

Made-up club names are shown as the real club: by `data/club_aliases.json`, by name, or when at least two players with that card club are all at the same real club. Otherwise the name on the card stays. If a site does not answer, the saved clubs are used.

### Photos

The build asks Transfermarkt's JSON API, 100 players per request. Players it does not answer for are read from their profile pages, up to `EFOOTBALL_TM_LIMIT` per run. On GitHub only the r.jina.ai reader reaches those pages. Its text output is tried first, then raw HTML, because the text sometimes keeps only the match carousel and the HTML is often a bot check.

Misses are logged as `null` (Transfermarkt has no photo; given up after `EFOOTBALL_TM_NULL_LIMIT`, counted in `tm_null` in `data/tm_img_cache.json`) or `blocked` (the page was not reached; retried next run, nothing counted). To settle one by hand:

- Open `https://tmapi.transfermarkt.technology/player/<id>`, which has a `portraitUrl` exactly when there is a photo. Put the URL under `transfermarkt` and remove the id from `tm_null`.
- `false` means the player has no photo and is never searched again; `null` is searched on every build.

### Positions

A player's page shows the selected card's positions as a map of the pitch, laid out like efHUB's: the main position brightest, then proficient, then semi-proficient. They come from the card's row in the players file (fields 4 and 5 of a row in `docs/players.json`).

### Player page

The days in the header count from the day the player took the selected card's position in any of the nation's squads (`posSince`), with the day the player joined the squad beside it (`joined`) when that is earlier. "Longest serving" on the Records page uses the same date for positions, and the day the player took the shirt number (`numberSince`) for numbers. The strip below shows the spells of the selected card; for a card outside the squads it shows every spell the player had, whose number equals `callups` in `docs/squads.json`. It starts at the first day in `docs/history.json`. Picking a card switches the header, rank chart, ladder and history together. In the history, joining one squad and leaving another on the same day reads as one move, and the rating is dimmed where it did not change.

### Attribute records

"Highest by attribute" on the Records page names the squad player with the highest value of each stat, as shown on the card's page: with its build and default boosters, without a manager. Tied players are all listed. Hovering a row, or clicking the attribute name, opens the top 10 for that attribute, with each player once by their best card. It reads `docs/cards.json`, so a card counts once its details have been read.

### Player previews

Hovering any link to a player with the mouse, or focusing one with the keyboard, opens a summary: card, rating, club, squad role and number, rank at the position, days in the squad and, on the pitch, Link-Up roles. Cards with [details](#card-details) also show playing styles, the four best attributes and special skills. A row of the attribute table opens its top 10 instead, whose players have the summary.

### Card details

A card's page has a section with its build and exact stats once its details have been read from efHUB. They are in `docs/cards.json`, made by `scripts/carddetails.py`; until then the page does not show the section.

- Epic, BigTime, Showtime: the build that gives the card's rating in the players file, found among the builds in `data/builds.csv` and efHUB's Max build. A build also counts for another number of the same card (same position, height, points and stats), such as a normal card and its "feat. NARUTO" version. While efHUB lists no level cap, the cap is guessed: the one whose Max build gives the rating. If nothing gives the rating, the page shows the stats before training.
- Highlight: the Max build. A trending card has no points left to spend, so it shows no build. If the rating in the players file is not the Max build's (for a trending card, the card's own), the run corrects the players file and redrafts the nation. A card at another position, or 3.00 or more away, is probably the wrong card: the log names it with `check` and nothing is changed.
- Standard: the stats at level 1, without a build.
- Rating: efHUB's formula in `scripts/efhub.py`, with the LMF/RMF Dribbling and Tight Possession coefficients corrected against published base ratings. "Rating" leaves boosters out, as in the players files. "With booster" and the stats include the card's default boosters.
- Training: level n of a category costs n/4 points, rounded up. A card has two points for each level above 1. Training stops at 99 for each stat; boosters are added afterwards and can pass it.
- The numbers on the pitch map are the rating at each position with the build, without boosters, so the main position agrees with the rating in the header.
- Cards with two playing styles have one for attack and one for defence, in that order in efHUB's data.

A site build in `site.yml` runs `scripts/update_card_details.py 23` to read the next 23 cards on efHUB and correct Highlight ratings. Card progress is printed as it runs. The order is Epic, BigTime, Showtime, Highlight, Standard, and the highest rating first within each. The cards are kept in `data/card_details.json`. After `EFOOTBALL_SITE_DETAIL_TTL_DAYS`, an Epic, BigTime or Showtime card without a level cap and a Standard card whose rating no longer agrees with its stats are read again. The condition letter is left out because it changes every week.

Builds are added to `data/builds.csv` by hand, under the card's number: the levels, `points_available` and `rating` are enough.

To collect new Vearwu builds, run the following from the repo root. Discovery and Bilibili downloads use `yt-dlp`. Frame extraction uses `ffmpeg`.

```sh
python3 engine/scripts/vearwu_builds.py discover > /tmp/vearwu-videos.csv
python3 engine/scripts/vearwu_builds.py frames '<Bilibili URL>' /tmp/vearwu-review --every 1
python3 engine/scripts/vearwu_builds.py frames '<Bilibili URL>' /tmp/vearwu-review --at 123
python3 engine/scripts/vearwu_builds.py import /tmp/vearwu-reviewed.csv
python3 engine/scripts/vearwu_builds.py import /tmp/vearwu-reviewed.csv --apply
```

Discovery covers the main channel and Vear的日常. Check multipart uploads and extended cuts, and select a part with `?p=2`. If Bilibili blocks channel discovery, open the channel directly and pass the video URL or a local video file to `frames`. Review one or two videos at a time. With Tesseract and the corresponding language data installed, add `--ocr eng+chi_sim` to an `--at` command for a text file beside each frame. Verify the extracted numbers against the image.

For an older card, first check `git show b056bf8:engine/data/vearwu_builds.csv`. Copy only reviewed rows for the intended card IDs into the import CSV. Use the header from `engine/data/builds.csv`. Record the card ID, video timestamp and link, point allocation and budget, and the rating with boosters off. The import checks point costs, filters to players with the same name and card type on the roster, and saves the lowest booster-off build per card from the reviewed batch if it improves on the recorded source minimum. Confirm the exact card edition during review. Update the player CSV rating separately where the source minimum differs.

### Drop-outs

Every drop-out in `docs/squads.json` keeps the type (`card_type`), positions (`prof`, `semi`) and art (`card`) of the card the player left the squad with, also after the row leaves the players file. The type and positions come from the file's history, the art from `card_cache.json` or else the previously published `squads.json`. A current pool card of the same position replaces the historical card on the player page, whatever its type, using the current rating and art when available. A card of the same type is preferred. The historical card is shown only when the pool has no card at that position. The feed links to the drop-out view (`#/player/<nation>/<player>/<POS>/dropped`). Without saved art the page shows the player's photo.

## GitHub schedule

All times are UTC. The jobs start at different times so that they do not compete for Transfermarkt or for pushes to `main`:

| Job | When |
|---|---|
| `matchday.yml` | every hour at :20 |
| `transfer-window.yml` | daily at 07:50; does nothing outside a transfer window |
| `ranking.yml` | when FIFA releases a ranking, and the 10th of the month at 18:50 |
| `retired-cards.yml` | the 1st of the month at 18:50 |
| `national-caps.yml` | the 20th of the month at 18:50, after the usual international breaks |

`site.yml` has no fixed time. It runs after a push to `main` and when another job starts it. Each run of a job makes at most one commit and one push.

## Match schedule

`.github/workflows/matchday.yml` keeps `cache/espn_schedule.jsonl` current and refetches squads after matches. It runs every hour at :20 and on manual dispatch, which takes an optional list of nation slugs to refetch now. Schedule and refetches share one workflow because both write the schedule file, and GitHub could drop one of two workflows in a shared concurrency group.

1. **Schedule.** `scripts/fetch_next_matches.py --due` fetches the nations again whose scheduled match kicked off between `EFOOTBALL_ESPN_RESULT_DELAY_HOURS` hours and 3 days ago (2 requests each, plus shared scoreboards). It then prints every nation whose cached ESPN squad is older than its newest played match, and every nation whose [group changed](#group-changes), at most `MATCHDAY_MAX_NATIONS`; the rest wait for the next hour. Failed lookups are retried on the next run.
2. **Full refresh.** When the last one (key `_full_refresh`) is `ESPN_SCHEDULE_FULL_DAYS` or more days old, the same command refreshes every nation with a populated players file: ESPN team id, newest played men's match and every scheduled match, from the team schedule and the scoreboards of the last `ESPN_SCHEDULE_BOARD_DAYS` days, which catch matches ESPN added late. It fails if no nation can be reached.
3. **Refetch.** Each due nation runs `./run_workflow.sh --refetch <nation>`, one after another, in a conda env `pes` with Transfermarkt reached through the WARP proxy (`TM_SOCKS_PROXY`). A nation without open questions takes under a minute; one with many ESPN players without a row takes several, since each is searched on pesdb.
4. **Record.** After each draft, `scripts/fetch_next_matches.py --complete <nation>` checks that the latest lineup is current and records its event ID and date in `cache/matchday.jsonl`. If the workflow or that check fails, the job restores the previous files, database and caches and marks the nation for retry. After processing the batch, it refreshes the schedule for those nations. The job reports any failed nations at the end.
5. **Commit.** One commit of `players/`, `squads/`, `pes.db`, `cache/` and `data/`, pushed with the rebase retry of `.github/actions/commit-push`. Its message says why the nations were refetched: `after matches`, `after matches or ranking changes` when a group changed, `after transfers` when `transfer-window.yml` started the job, or `on request` for nations named by hand. Then `site.yml` is started, since a push made by a workflow does not trigger others.

GitHub skips many hourly runs, so the `wait` job does not rely on them. `fetch_next_matches.py --next-due <time of the last check>` prints when the next match becomes due, if that is within `MATCHDAY_WAIT_HOURS`. The job sleeps until then (at most 5 hours, since a GitHub job may last 6) and starts `matchday.yml` again. Only one `wait` job exists at a time, it never blocks a manual dispatch, and the run shows as in progress while it waits. To stop it, cancel the run or disable the workflow.

The job commits `pes.db`, which git cannot merge, so pull before running `run_workflow.sh` locally. Run `python3 engine/scripts/fetch_next_matches.py [<slug> ...]` to refresh the schedule by hand.

### Group changes

`.github/workflows/ranking.yml` runs `scripts/update_ranking.py`. FIFA's page names the next release, which is kept in `data/ranking.json` (`next_update`). Once that time has passed, the hourly `matchday.yml` starts `ranking.yml`, every hour until the new ranking is out. A run on the 10th of each month catches a release date FIFA has moved. When FIFA has published a new ranking, it commits `data/ranking.json`, rebuilds the site and starts `matchday.yml`. It does not draft squads itself, so only one workflow on GitHub refetches nations and writes `pes.db`.

`fetch_next_matches.py --due` finds the nations to redraft by comparing the number of squads in `squads/<country>.txt` with the number the nation's group gets. A nation therefore stays due until its redraft is committed, also when a run fails or is dropped. Nations without cards are included.

## Highlight cards of players who moved

`run_workflow.sh` starts each nation with `scripts/prune_moved_highlights.py` (not with `--lineup-only`). It removes a Highlight row when the player has left the club on the card, by transfer or on loan, and never touches other card types. The terminal lists the removed rows, the log also those it kept or could not decide. `--dry-run` shows the same without changing the file.

1. **Club on the card.** efHUB's page of a player names the club of each of the player's cards (one request per player, kept in `cache/highlight_club.jsonl`). Made-up names are read through `data/club_aliases.json`.
2. **Current club.** Asked from Transfermarkt's JSON API on every run. A reserve or youth team counts as its first team. When the two clubs differ, the transfer history is read.
3. **National-team cards.** A card that names a nation, no club, or a made-up club without an alias belongs to the club the player was at when the card was released. pesdb's search can be limited by release date, so usually one search per player answers it. The result is kept.
4. **Back from a loan.** When the player has returned from the club on the card to the parent club, the row stays until the transfer window of the parent club's country closes: the end of the first registration period that closes on or after the return, from inside.fifa.com, or at most a year after the return. A loan that becomes a permanent move shows as a return and a new transfer a few weeks later, and counts as one stay.

A row stays, listed as not decided, when:

- a site does not answer, or the player has retired or has no club;
- a goalkeeper's card is linked to an outfield player or the reverse;
- pesdb does not list the card;
- the row is new: the player must have been through the workflow once, and the card must be in `data/card_cache.json`, which the site build fills.

Review auto-learned club aliases in `data/club_aliases.json` and correct any wrong mappings there.

### Daily check in transfer windows

`.github/workflows/transfer-window.yml` runs `scripts/transfer_window.py` every day at 07:50 UTC. While a transfer window is open in the Premier League, LaLiga, the Bundesliga, Serie A or Ligue 1, it applies the rules above to every nation's Highlight cards. For the nations it only lists the cards to remove; the job then starts `matchday.yml` for the affected nations, which removes the cards, looks for replacements, redrafts the squads and rebuilds the site.

- **Window.** From the first of the five leagues to open until the day after the last one closes, because deadline-day transfers appear late and cards of players back from a loan are removed only once the window has closed. Outside it the job does nothing.
- **Dates.** They come from FIFA's calendar on inside.fifa.com and are kept in `data/transfer_windows.json`. On a league's last day the job reads its next window. FIFA often publishes a new season's dates later, so it asks again every day until they are there.
- **No answer.** When a site does not answer for three nations in a row, the check stops, the cards found so far are still handed over, and the run is marked as failed. The next day checks everything again.
- **Reserve list.** Its Highlight cards follow the same rules, and the job removes them from `players/_reserve.csv` itself. A card not yet matched to a Transfermarkt player is listed as not checked; `scripts/reserve.py` matches it.

## Special cards of retired players

`.github/workflows/retired-cards.yml` runs `scripts/update_retired_cards.py` on the 1st of each month at 18:50 UTC, and on manual dispatch. It asks Transfermarkt's JSON API for the current status of every player with a Showtime, BigTime or Epic card, in the nations and on the reserve list:

- **Showtime**, player retired: the row is removed.
- **BigTime**, player retired: the row becomes Epic.
- **Epic**, player no longer retired: the row becomes BigTime.

A player who has died counts as retired, and one without a club does not. When Transfermarkt gives no clear status, the row stays and is listed as not checked. Changed nations are loaded into `pes.db` and drafted again; if that fails, the nation keeps its old rows and the run is marked as failed. If Transfermarkt does not answer, nothing changes and the run fails; start it again by hand.

`pes.db` cannot be merged, so when `main` moves during the check, the job starts again from the new `main`. After a push it starts `site.yml`. `--dry-run` lists the changes without saving them.

## Reserve list

`players/_reserve.csv` holds special cards of players no national team has called up yet, without a nation. After the lineup step of every run (not with `--lineup-only`), `scripts/reserve.py` compares the nation's latest ESPN squad with the list.

1. **Name.** The names are compared by the rules of [Recent flags](#recent-flags). Nothing is requested while no name fits.
2. **Player behind the card.** The card is found on pesdb by name, position, type and rating, and its player on Transfermarkt by club, age, height and nationality (once per card, kept in `cache/reserve.jsonl`). Japanese names are also searched with the name order swapped. A card that cannot be identified stays on the list, is named in the log and is looked up again after 14 days. To settle one by hand, add the Transfermarkt id to `data/overrides.json` under `_reserve`.
3. **Same person.** The birth dates on ESPN and Transfermarkt must be equal, or Transfermarkt must list the player in that national team. Names alone are not enough: Chelsea's Jamie Gittens matches Grenada's Jamal Gittens.
4. **Highlight cards** go through the [moved-player check](#highlight-cards-of-players-who-moved) first, and are removed instead of called up if the player has left the club.
5. **Call-up.** All of the player's cards move into `players/<country>.csv` with `recent` `true`, and the ESPN shirt number is stored. A card replaces a Standard card of the player at the same position. A card pinned by hand in `data/card_cache.json` is kept. The card image stays `likely` in the nation unless it was confirmed on the reserve list.

The site shows these cards under the nation printed on the card, like cards of that nation that were never selected; the drafter does not read the list, so they cannot be picked before a call-up. The site build writes them to `docs/players.json` under `_reserve`, with the card and player found in step 2 and the card's nation from efHUB (kept in `data/site_clubs.json`, `nations`). A card not looked up yet is searched by name like the cards of a nation, and gets its player photo after `reserve.py` has identified it. The images start as `likely` and are confirmed with `scripts/card_server.py`. Picking another card there also replaces the one saved in `cache/reserve.jsonl`; its player is looked up again by `reserve.py` or at the call-up.

The terminal lists called-up and removed cards. If a line of the list cannot be read, the run shows it, calls nobody up and goes on. `python engine/scripts/reserve.py ["<name>"]` identifies the whole list, or one player, ahead of time.

## Recent flags

`scripts/fetch_number.py` rewrites the `recent` column on every run.

**Latest squad.** The roster of the nation's most recent completed ESPN match, or the one `--game-index` or `--gameid` picks, as listed and never merged with other matches. Women's matches and teams are skipped. When the match lists no players for the nation, every row is set `false` (37 of 211 nations as of 2026-12-19). A match that lists only the starting XI is used as it is.

**Cache.** The squad is kept in `cache/espn_lineup.jsonl` and reused until `cache/espn_schedule.jsonl` shows a newer match that kicked off at least `EFOOTBALL_ESPN_RESULT_DELAY_HOURS` hours ago. The log says what it is waiting for. `--refetch`, `--lineup-only`, `--game-index` and `--gameid` always fetch again; a squad fetched for an older match is never reused by a later plain run. If ESPN fails, the cached squad is used.

**First pass.** Names are compared allowing initials, either name order and small spelling differences, plus `PLAYER_NAME_ALIASES` (by nation slug) and `ESPN_EVENT_PLAYER_NAME_OVERRIDES` in `jersey_fetch/constants.py`. Surnames are stricter than given names: two edits only when they have 7 or more letters or differ only in vowels and doubled letters ("Lasheen"/"Lashin"), otherwise one ("Diop" is not "Diong").

**Second pass.** Squad players and rows still unmatched are compared with each other, and a pair must be unique both ways:

- The same name apart from hyphens and apostrophes matches outright.
- Another name of the row's player may match: the Transfermarkt display and full names, the first given name with each later name, the official name in `pes.db`, or a pesdb name identified with the player.
- Every word of one name may appear in order in the other, if the first names agree and the ESPN position group fits ("Moses Atede" is "Moses Atede Jona").
- A one-word row name may match a closely spelled word of the ESPN name ("Kelliano" is "Manuel Keliano"), but then the shirt number must agree.

Except for the first case, cached Transfermarkt data must confirm the player: the ESPN shirt number is one of the player's national numbers, or, with no number to compare, the player is on the nation's squad page for this or last season or a current national player. Numbers that disagree reject the match. Given names must agree, so brothers stay apart (Kasey Bos is not Jordan Bos).

**Hints.** A squad player with the same first name, position group, surname initial and a Transfermarkt number of an unmatched row is reported as a hint and left `false`. If it is the same player, add a `PLAYER_NAME_ALIASES` entry. `EXCLUDE_FROM_ESPN_RECENT` forces a name to `false`.

**Players who share a name.** Flags and squad history are kept by name, so two players of one nation must not have the same name in the players file. Give one of them a longer or different real name ("Allan Elias" beside "Allan", "Idrissa Gana Gueye" beside "Idrissa Gueye"), pin both ids in `MANUAL_ID_OVERRIDES`, add the name on the card to `data/card_names.json`, and rename the row's key in `data/card_cache.json`. If the renamed player was already in a squad, add the old name and position to `SPLIT_NAMES` in `scripts/efootball_build.py` so the history moves along.

**Numbers.** A `recent` player gets the shirt number of that match as jersey row 0 in `pes.db`, above the Transfermarkt history, because the draft locks a recent player's first number. It replaces the row of an older match. If ESPN lists no number, the Transfermarkt numbers stay as they are. Only `--refetch` removes the row of a player who is no longer `recent`.

**Standard search.** Rows it adds get `recent` and the shirt number the same way. It remembers no verdicts between runs, so a flag change that opens or closes a slot is picked up on the next run. Squad players with no row are looked up on pesdb only with `--refetch`.

## Card images

Card art comes from efHUB, found through pesdb.net's player search by name and main position, and is cached in `data/card_cache.json`. The site falls back to the player photo, then initials.

- A special card is the newest matching card as of the date the row's current rating first appeared in git history. Rows added or edited after `EFOOTBALL_CARD_NEWEST_AFTER` take the newest card of that type, player and position.
- `Standard` matches the card whose OVR equals the whole-number part of the rating (nearest card if none is exact, marked approximate).
- `Epic` and `BigTime` are interchangeable; `Showtime` matches Show Time cards; `Highlight` covers Highlight and Trending cards.
- Standard cards are `confirmed`. Special-card picks are `likely` until confirmed by hand or with `scripts/card_server.py`.
- Confirmed cards are not looked up again unless the row's rating changes. Then earlier rejections are cleared, the newest-card rule applies, and a different card comes back as `likely`. Changing a row's card type or position makes it a new row.

If the name search finds nothing, pesdb is searched by nationality, position and (for Standard) exact OVR, and names are matched loosely: a shared surname or given name, transliteration variants (ch/č, zh/j, kh/x), double letters, either name order, or a nickname prefix (Miguelito/Miguel). A Standard card is also tried at any position if the full name matches. Players no rule can match go in `data/card_names.json` (country → name in the players file → name on pesdb).

To review likely picks, run `python3 engine/scripts/card_server.py` and open http://localhost:8000 to confirm or replace them.

Try one lookup: `python3 engine/scripts/cardfetch.py "Thierry Henry" CF Epic 100.03` (a country slug as a fifth argument enables the nationality fallback).

## Running locally

Setup: `conda create -n pes python=3.12 -y && conda activate pes && pip install -r engine/requirements.txt && python -m playwright install chromium` (`run_workflow.sh` activates the `pes` env; override with `ENV_NAME`).

```bash
./run_workflow.sh                       # every nation
./run_workflow.sh france germany        # specific nations
./run_workflow.sh backup                # a whole group
./run_workflow.sh --lineup-only france  # refetch the ESPN lineup; refresh recent and seed numbers only
./run_workflow.sh --refetch france      # refetch the lineup + reseed numbers; scrape new players
./run_workflow.sh --rescrape france     # full Transfermarkt re-scrape (slow)
python3 engine/scripts/draft_gameplan.py france     # redraft from existing pes.db data
python3 engine/scripts/efootball_build.py           # rebuild the site JSON (not done by run_workflow.sh)
```

Each run is written to `logs/workflow-*.log` (kept for three days). The terminal shows only Highlight cards removed, reserve cards called up and changed squad places with their before and after values.

With `--refetch` or `--rescrape`, ESPN squad players without a row are looked up on pesdb, and those with a Standard card get a row with `recent` `true`. `--rescrape` also clears the nation's results in `cache/standard_tm.jsonl`, negatives included. `--lineup-only` adds nothing.

To preview the site, run `python3 -m http.server -d docs 8000` and open http://localhost:8000.

`--game-index N` uses the Nth most recent match. If Transfermarkt shows a bot check, rerun with `TRANSFERMARKT_INTERACTIVE=1` to verify in a browser window. Shell completion for nation names is in `completions/run_workflow.zsh` (zsh).

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `EFOOTBALL_CARD_LIMIT` | `150` | Card lookups per build run |
| `EFOOTBALL_CARD_DELAY` | `6` | Seconds between card requests |
| `EFOOTBALL_CARD_TTL_DAYS` | `7` | Days before a missed card lookup is retried |
| `EFOOTBALL_CARD_TYPES` | `all` | Card types to look up: `all`, `special`, `standard` |
| `EFOOTBALL_CARD_NEWEST_AFTER` | `2026-11-23` | Rows changed after this date take the newest card |
| `EFOOTBALL_TM_LIMIT` | `23` | Transfermarkt profile pages read for photos per build run, when the JSON API does not answer |
| `EFOOTBALL_CARD_BLOCK_ABORT` | `3` | Failed card searches in a row before the build stops looking up cards |
| `EFOOTBALL_TM_NULL_LIMIT` | `3` | Times Transfermarkt may answer "no photo" for a player before the build stops asking |
| `EFOOTBALL_TM_ERROR_LIMIT` | `5` | Failed photo lookups for a player before the build stops asking |
| `EFOOTBALL_TM_BLOCK_ABORT` | `3` | Blocked profile pages in a row before the build stops reading them |
| `TM_BLOCKED_RETRIES` | `2` | Extra tries for a blocked profile page in the site build |
| `TM_BLOCKED_WAIT` | `45` | Seconds before each of those tries |
| `TM_MIN_INTERVAL` | `2.0` | Seconds between the site build's Transfermarkt requests (`tmfetch.py`) |
| `TM_TIMEOUT` | `30` | Timeout in seconds of those requests |
| `EFOOTBALL_SITE_CARD_LIMIT` | `20` | Players whose special cards' clubs are looked up on efHUB per build run, and cards dated on pesdb |
| `EFOOTBALL_SITE_CLUB_LIMIT` | `1500` | Players whose club is looked up per build run |
| `EFOOTBALL_SITE_CLUB_TTL_DAYS` | `14` | Days before a player's club is looked up again |
| `EFOOTBALL_SITE_DETAIL_LIMIT` | `23` | Cards `update_card_details.py` reads per run when no number is given |
| `EFOOTBALL_SITE_DETAIL_TTL_DAYS` | `7` | Days before a card without a level cap, or a Standard card with a new rating, is read again |
| `TRANSFERMARKT_INTERACTIVE` | unset | `1` opens a browser for Transfermarkt verification |
| `TRANSFERMARKT_PROFILE_DIR` | `.transfermarkt-browser` | Browser profile that keeps the passed check (interactive mode only) |
| `PLAYWRIGHT_BROWSER_CHANNEL` | unset (`chrome` in interactive mode) | Installed browser Playwright starts; `chromium` is its own |
| `EFOOTBALL_PESDB_VERSION_CHECK_MINUTES` | `60` | Minutes between checks of pesdb's Updates page for a new game version |
| `EFOOTBALL_PESDB_LIST_TTL_HOURS` | `24` | Hours a cached pesdb list is reused, only while the game version is unknown (a list fetched before the most recent Thursday is never reused) |
| `EFOOTBALL_PESDB_MIN_INTERVAL` | `6` | Seconds between pesdb list/search requests |
| `EFOOTBALL_PESDB_LIST_MAX_PAGES` | `60` | Max pages fetched for one pesdb nation list (per position) |
| `EFOOTBALL_EFHUB_TTL_DAYS` | `30` | Days before a cached efHUB rating is refreshed, only while the game version is unknown |
| `EFOOTBALL_EFHUB_MIN_INTERVAL` | `6` | Seconds between efHUB page loads |
| `EFOOTBALL_TM_MIN_INTERVAL` | `10` | Seconds between Transfermarkt requests in the Standard step (faster gets HTTP 403) |
| `EFOOTBALL_TM_CLUB_TTL_DAYS` | `30` | Days a cached Transfermarkt current club is reused |
| `EFOOTBALL_TM_REJECT_RETRY_DAYS` | `7` | Days before a card whose candidates all failed the club check is searched again |
| `EFOOTBALL_TM_NOTFOUND_RETRY_DAYS` | `14` | Days before a card no source could identify is searched again |
| `EFOOTBALL_TM_ROSTER_TTL_DAYS` | `14` | Days a current-season national squad page is reused (past seasons: a year) |
| `EFOOTBALL_TM_QUICK_TTL_DAYS` | `14` | Days a Transfermarkt quick-search result is reused |
| `EFOOTBALL_ESPN_RESULT_DELAY_HOURS` | `3` | Hours after kickoff before a scheduled match counts as played and the cached ESPN squad is fetched again |
| `ESPN_REQUEST_TIMEOUT` | `30` | Timeout in seconds of an ESPN request |
| `ESPN_REQUEST_RETRIES` | `5` | Tries per ESPN request (timeouts and status 429, 502, 503, 504) |
| `ESPN_RETRY_BACKOFF_SEC` | `1.0` | Wait before the second try, doubled each time up to 30 s |
| `ESPN_SCHEDULE_TIMEOUT` | `30` | Timeout of a team schedule request |
| `ESPN_SCOREBOARD_TIMEOUT` | `ESPN_REQUEST_TIMEOUT` | Timeout of a scoreboard request |
| `ESPN_SCOREBOARD_RECENT_DAYS` | `14` | Days of scoreboards searched for a nation's latest match |
| `ESPN_SCHEDULE_BOARD_DAYS` | `8` | Days of ESPN scoreboards `fetch_next_matches.py` scans for matches missing from team schedules |
| `MATCHDAY_MAX_NATIONS` | `30` | Most nations `matchday.yml` refetches in one run |
| `MATCHDAY_WAIT_HOURS` | `24` | How far ahead a `matchday.yml` run waits for the next match to become due |
| `ESPN_SCHEDULE_FULL_DAYS` | `7` | Days between full schedule refreshes in `fetch_next_matches.py --due` |
| `TM_SOCKS_PROXY` | unset | `host:port` of a SOCKS5 proxy for every Transfermarkt request (set by the WARP action on GitHub) |
| `EFOOTBALL_CACHE_DIR` | `cache/` | Where the scraper caches live |
| `EFOOTBALL_DEBUG_HTML` | unset | `1` saves Transfermarkt pages with no national numbers under `debug_html/` |
| `EFOOTBALL_WINDOW_TTL_DAYS` | `14` | Days a FIFA association's transfer window dates are reused |
| `EFOOTBALL_UNDATED_RETRY_DAYS` | `14` | Days before a Highlight card pesdb does not list is dated again |
| `EFOOTBALL_WORKFLOW_REPORT` | set by `run_workflow.sh` | File that collects the removed and called-up cards shown in the terminal (`common/report.py`) |
| `EFOOTBALL_SKIP_SITE_BUILD` | `0` | `1` makes `run_workflow.sh` skip the manager refresh at the end (set by `matchday.yml`) |
| `EFOOTBALL_WORKFLOW_LOCK_HELD` | set by `run_workflow.sh` | Tells the scripts not to hold `.workflow.lock` until they end (see [Locks](#locks)) |
| `JINA_API_KEY` | unset | Key for the r.jina.ai reader used for Transfermarkt profile pages (a repository secret on GitHub) |
| `SQUAD_SIM_DB` | `pes.db` | Database used by `scripts/squad_sim.py` when run directly |

## Scripts

- `scripts/efootball_build.py`: builds the site JSON, photos, card images, and squad history. `--nations <nation> ...` updates only those nations in `docs/squads.json`. `--history-only` recalculates the dates and drop-outs in `docs/squads.json` and `docs/history.json` from git, offline; it stops if the squad files differ from the published ones.
- `scripts/card_server.py`: a local page at http://localhost:8000 (`--port`) for confirming or replacing card images (`card_review.html`); the site itself is at `/index.html`.
- `scripts/print_squad_changes.py`: the squad, manager, captain and Link-Up changes `run_workflow.sh` shows in the terminal (`--squads-only` leaves out all but the squad).
- `scripts/draft_gameplan.py`: drafts a nation's squad(s) into `squads/<country>.txt`.
- `scripts/fetch_number.py`: refreshes the `recent` column from the latest ESPN squad and loads Transfermarkt jersey history into `pes.db`.
- `scripts/fetch_next_matches.py`: records each nation's latest played and scheduled ESPN matches for every nation or the given slugs; `--due`, `--next-due`, `--complete` and `--retry` are for `matchday.yml` (see [Match schedule](#match-schedule)).
- `scripts/fetch_game_data.py`: loads `players/<country>.csv` into `pes.db`.
- `scripts/reserve.py`: the [reserve list](#reserve-list); called by `fetch_number.py`.
- `scripts/reserve_store.py`: the card and player saved for each reserve card, shared by `reserve.py`, the site build and `card_server.py`.
- `scripts/history_files.py`: reads players and squad files of any age, old text formats included, for the site build.
- `scripts/update_ranking.py`: updates `data/ranking.json` from FIFA and prints the nations whose group changed (run by `ranking.yml`; `--due` tells whether the next release date has come).
- `scripts/transfer_window.py`: the [daily Highlight check](#daily-check-in-transfer-windows) and the transfer window dates (`--dry-run`, `--windows-only`).
- `scripts/update_retired_cards.py`: the monthly [retirement check](#special-cards-of-retired-players) (`--dry-run`).
- `scripts/prune_moved_highlights.py`: removes Highlight rows of players who left the club on the card (`--dry-run` only lists them).
- `scripts/prune_unconsidered_standard.py`: removes Standard rows that can never be selected.
- `scripts/fill_standard.py`: the [Standard auto-fill](standard_autofill.md).
- `scripts/efhub.py`: efHUB two-decimal rating and positions for a card id (`python engine/scripts/efhub.py <card id>`).
- `scripts/standard_numbers.py`: Transfermarkt id and national numbers for pesdb Standard cards; `<country> --clear` drops the nation's cache.
- `scripts/squad_sim.py`: in-memory draft simulation and worse-slot check against `squads/<country>.txt`.
- `scripts/cardfetch.py`: card lookup and matching against pesdb.net.
- `scripts/cachedb.py`: the JSON-lines cache store under `cache/`.
- `scripts/gamever.py`: the current game data version from pesdb's Updates page; pesdb lists and efHUB ratings fetched under an older version are refetched. A fetch on an update's release day counts as the older version.
- `common/files.py`, `common/pace.py`: reading and writing JSON and other files safely, and the wait between requests to one site.
- `common/runlock.py`: the workflow locks (see [Locks](#locks)).
- `scripts/identity.py`: matches cards to Transfermarkt players from national squad pages and efHUB fingerprints.
- `scripts/tmfetch.py`, `scripts/imgcache.py`: Transfermarkt photo fetching and cache.
- `scripts/card_release.py`: the club a player was at when a card was released, from Transfermarkt's transfers and pesdb's date-limited search; used by the Highlight check and the site build.
- `scripts/siteclubs.py`: finds the club shown for each card on the site (the club on the card, else the player's current club).
- `scripts/carddetails.py`: the stats, boosters and builds behind the site's [card details](#card-details).
- `scripts/update_card_details.py <number>`: reads that many more cards, corrects Highlight ratings and rebuilds what changed.
- `scripts/squad_managers.py`: reads manager cards and starter card details from efHUB and publishes the [manager](#squad-managers), formation and captain of each squad (`--refresh <limit>`, `--starter-details <limit>`, `--catalog-only`).
- `scripts/defensive_formation.py`: picks the [defensive formation](#defensive-formations); used by `squad_managers.py`.
- `scripts/squad_tactics.py`: the captain and the left/right placement of paired starters; used by `squad_managers.py` and `refresh_national_caps.py`.
- `scripts/refresh_national_caps.py`: reads starters' senior caps and captain markers from Transfermarkt (`--limit`; with nations it only reads their missing starters); run by `national-caps.yml` and `run_workflow.sh`.
- `scripts/import_starter_details.py <bundle>`: imports starter card details from a downloaded card bundle.
- `scripts/sort_players.py`, `scripts/prune_db.py`, `scripts/merge_json_conflict.py`: maintenance (sort player files, drop orphaned DB rows, merge JSON conflicts).

## Code structure

`run_workflow.sh` runs six scripts per nation. Each script is a thin command-line layer over modules that do one job each:

| Step | Script | Work done in |
|---|---|---|
| 1 | `scripts/prune_moved_highlights.py` | removes Highlight rows of players who moved, before anything else reads the players file |
| 2 | `scripts/fetch_number.py` | `jersey_fetch/run.py` (orchestration), `jersey_fetch/player_ids.py` (which player a row is), `jersey_fetch/lineup.py` and `espn.py` (latest ESPN squad, `recent`), `scripts/reserve.py` (call-ups from the reserve list), `jersey_fetch/transfermarkt.py` and `discovery.py` (Transfermarkt pages and searches), `jersey_fetch/storage.py` (players and jersey tables, manual overrides) |
| 3 | `scripts/fetch_game_data.py` | reads `players/<country>.csv` and replaces the nation's `game_data` rows |
| 4 | `scripts/fill_standard.py` | `scripts/standard/` |
| 5 | `scripts/prune_unconsidered_standard.py` | `gameplan.squads.draft_squads` with a candidate observer |
| 6 | `scripts/draft_gameplan.py` | `gameplan.squads` and `gameplan.render` |

`--lineup-only` runs steps 2 and 3 only. `--rescrape` runs `scripts/standard_numbers.py <country> --clear` before step 4. After step 6, `common/runlock.py prune` runs `scripts/prune_db.py`, which drops players no nation uses any more from `pes.db`.

`gameplan/` drafts squads; apart from reading `pes.db` it has no side effects:

- `models.py`: `PlayerRole`, `Assignment`, `DraftedSquad`.
- `constants.py`: slot sets and card-type helpers (`is_standard`, `card_priority`, `plays_slot`).
- `data.py`: loads a nation's `game_data` rows as roles by position.
- `formation.py`: the default formation and the special-tier slot switch.
- `lineup.py`: initial starters (stages A–D) and substitutes.
- `jerseys.py`: `JerseyHistory` (jersey rows read once per drafting call) and number assignment.
- `candidates.py`: replacement candidates, number swaps and substitute refills.
- `builder.py`: `GameplanBuilder`, which resolves jersey failures, fills vacancies, upgrades substitutes and picks wildcards in the order of `draft_gameplan_rules.txt`.
- `squads.py`: how many squads each group gets (`SQUADS_PER_GROUP`) and the First to Fourth squads, each excluding the cards earlier squads used.
- `render.py`: a drafted squad as rows for `common/squadfile.py`, which writes the table.
- `snapshot.py`: squads as plain dicts, from a draft or from the rows of `squads/<country>.txt`.
- `compare.py`: slot ranks and the worse-slot comparison used by `fill_standard.py` and `squad_sim.py`.

`scripts/standard/` is the Standard auto-fill:

- `data.py`: players-file rows, `card_cache.json`, `card_names.json`, pending targets, player renames in `pes.db`.
- `cards.py`: current pesdb list status, efHUB entries, position helpers and the outfield-GK check.
- `matching.py`: matching rows to cards and Transfermarkt players by name, club and identity.
- `sync.py`: step 1 (sync existing rows) and the renames it plans.
- `targets.py`: worse-slot and upgrade targets, their keys and whether they are still open.
- `search.py`: `Search`, which simulates drafts in an in-memory copy of `pes.db` and runs the tier walks, probes, additions, relinks, rounds and pending targets.
- `write.py`: writes the players file, `card_cache.json` and `card_names.json`, then reloads the nation into `pes.db`; if any step fails it restores those files and `standard_pending`.
- `espn.py`: Standard rows for ESPN squad players without a row (`--refetch`).

External services sit behind `scripts/cardfetch.py` (pesdb), `scripts/efhub.py` (efHUB), `scripts/standard_numbers.py` with `jersey_fetch/transfermarkt.py` (Transfermarkt) and `jersey_fetch/espn.py` (ESPN). Each paces its own requests and caches through `scripts/cachedb.py`. The `pes.db` schema is in `common/db.py` and the repository paths in `common/paths.py`.

These interfaces are kept stable: the players and squad file formats (`common/playerfile.py`, `common/squadfile.py`), the `pes.db` schema, the cache files and their keys, `standard_pending` targets (keyed by `standard.targets.target_key`), and the candidate observer `(role, slot, stage)` prune relies on.

When equally rated best candidates compete for two open slots, the slot that comes first in the formation wins (`gameplan.lineup.fill_best_first`). `fetch_number.py` starts Chromium only when a player's Transfermarkt id has to be searched for or a curl request for a profile page fails.

### Locks

Two workflow runs (for example `backup` and `contender` in two terminals) run at the same time; they do not take turns. Do not run the same nation twice at once.

- `.workflow.active`: every run holds a shared lock on it while it works on a nation. `prune_db.py` needs it exclusively and is skipped while another run is active.
- `.workflow.lock`: an exclusive lock. Inside a workflow run it is taken only around writes to files all nations share (`data/club_aliases.json`, `data/card_cache.json`, `data/card_names.json`, the reserve list). The workflow scripts in the table above, `prune_db.py` and `standard_numbers.py` hold it until they end when started on their own. Whoever has to wait prints which process holds it.

## Tests

`python -m unittest discover -s engine/tests -t engine` runs the suite (Python 3.12 or later, with the packages in `requirements.txt`). The tests build small synthetic rosters in in-memory SQLite and never write `pes.db`, the nation files or `cache/`: the suite points `EFOOTBALL_CACHE_DIR` at a temporary folder.

| File | Covers |
|---|---|
| `test_drafting.py` | the draft rules: starter stages, substitutes, unique players and numbers, jersey failures, formation switches, squad counts and card exclusion |
| `test_render.py` | the squad file format, read back unchanged for every group |
| `test_repository_squads.py` | every ranked nation has valid files, and redrafting from a copy of `pes.db` gives the same squads (skipped without `pes.db`) |
| `test_files.py` | the players file format (loose and old rows, line numbers of bad rows) and choosing nations and groups |
| `test_prune.py` | prune keeps bench and wildcard cards |
| `test_squad_changes.py` | the change summary in the terminal |
| `test_recent_names.py` | ESPN names that must or must not match a row, and nations ESPN's team search misses |
| `test_recent_numbers.py` | a recent player's ESPN number as jersey row 0 |
| `test_number_fetch.py` | which Transfermarkt id a row gets, and reading a shirt-number page for a Standard card |
| `test_espn_card_alias.py` | `PLAYER_NAME_ALIASES` when looking up the card of a player without a row |
| `test_reserve.py` | who is called up from the reserve list, and which cards are kept |
| `test_reserve_cards.py` | reserve cards on the site: images start as likely, and confirming or replacing one |
| `test_update_ranking.py` | when a ranking is due, and saving a release date FIFA has moved |
| `test_transfer_window.py` | the combined window, reading the next one on the last day, and which nations and reserve cards are affected |
| `test_retired_cards.py` | which special cards are removed or change type, and nations left unchanged on failure |
| `test_moved_highlights.py` | which Highlight rows go: transfers, loans, the window deadline, national-team cards, missing answers |
| `test_standard_search.py` | the Standard search with faked sites: knock-ons, rounds, pending targets, GK tiers |
| `test_other_nationality.py` | cards of squad players listed under another nationality |
| `test_squad_page_identity.py` | cards matched on national squad pages, with and without a club |
| `test_transfermarkt_requests.py`, `test_page_loading.py` | one curl request and at most one browser load per page, and retries of aborted loads |
| `test_match_wait.py` | when a matchday run waits for the next match |
| `test_group_change.py` | nations that are due because their group changed |
| `test_site_clubs.py` | the club shown for each card on the site |
| `test_site_dropouts.py` | the card type, positions and art a drop-out keeps |
| `test_site_photos.py` | photos from the JSON API, and profile pages only for players it leaves out |
| `test_site_vacant.py` | empty starting places of every squad, and the same history rows from old and new files |
| `test_site_serving.py` | the day a player took a position or shirt number |
| `test_card_details.py` | card details: reading efHUB pages, choosing the build, corrected Highlight ratings, and the files CI commits |
| `test_squad_managers.py` | the manager ranking, updating single nations and the weekly check for new manager cards |
| `test_nation_build.py` | a build of single nations keeps every other saved card and looks up no confirmed one |
| `test_shared_names.py` | no two pinned players of a nation share a name, and squad history follows a renamed one |
| `test_squad_tactics.py` | captains, left/right placement and defensive formation mappings |
| `test_refresh_national_caps.py` | which appearances count as senior caps, and which careers are read first |

# efootball reference

Details moved out of the [README](../README.md): repo layout, file formats, the site pipeline, Standard auto-fill, card images, workflow flags, environment variables and scripts.

## Repo layout

```
players/<country>.csv        a nation's player pool (special cards by hand, Standard cards by the workflow)
players/_reserve.csv         cards of players no nation has called up yet (by hand)
squads/<country>.txt         a nation's drafted squads (generated)
scripts/                     command-line entry points and site build
  standard/                  Standard-card sync and search behind fill_standard.py
jersey_fetch/                ESPN lineup + Transfermarkt jersey scraping
gameplan/                    draft builder (lineup, formation, jerseys, squads, rendering, slot comparison)
common/                      nations and groups, the players and squad file formats, workflow lock, pes.db schema and paths
tests/                       unittest suite (synthetic rosters, temporary databases)
reference/                   draft rules (draft_gameplan_rules.txt) and this reference (workflow.md)
data/                        JSON kept out of pes.db (all committed):
  ranking.json               FIFA ranking snapshot: the list of nations and the group of each
  card_cache.json            card image ids per player row (also written by CI)
  img_cache.json             FotMob photo ids (written by CI)
  tm_img_cache.json          Transfermarkt photo URLs (written by CI)
  site_clubs.json            club on each special card and current club of each player, for the site's Players page (written by CI)
  overrides.json             hand-edited Transfermarkt id overrides
  card_names.json            hand-edited players-file name -> pesdb name
  club_aliases.json          made-up eFootball club names -> real clubs (auto-learned, reviewed)
  fifa_codes.json            Transfermarkt country id -> FIFA association code, for transfer deadlines
docs/                        static site: index.html, squads.json, players.json, history.json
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
  standard_pending.jsonl     unfinished auto-fill searches, resumed on the next run
  highlight_club.jsonl       club on each Highlight card, club at a card's release, club names and transfer windows
  reserve.jsonl              pesdb card and Transfermarkt player of reserve-list cards, and birth dates of ESPN players compared with them
run_workflow.sh              local workflow wrapper
.github/workflows/           site.yml (build on push to main), matchday.yml (hourly: ESPN schedule, refetch nations whose match ended), tm-probe.yml (diagnostic)
```

Groups follow the FIFA men's ranking: `contender` (1-20), `challenger` (21-50), `backup` (51-100), `reserve` (101+). Slugs follow FIFA labels (`cabo-verde`, `korea-republic`); scripts take a bare slug such as `france`. A nation's group is only recorded in `data/ranking.json`, so a nation that changes group keeps its files where they are.

Until December 2026 the files were `nations/<group>/<country>/<country>_players.txt` and `<country>.txt`. The site build still reads those from git history for the dates on the site (`scripts/history_files.py`), which is the only place that knows the old paths and formats.

A players file may have no rows: the workflow still searches the nation's Standard cards and adds the ones it can use, and the squad stays `VACANT` if there are none. The website overview leaves a nation out until all 11 starters are available.

## File formats

The players files are CSV with a header row, because they are typed and edited; the squads are text tables, because they are only read. Values in a players file are separated by a comma and a space, so they read well as text and still open in a spreadsheet or on GitHub as a table. Lists of positions inside one column are separated by spaces.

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

Rows can be typed or pasted in any order and loosely: `recent` may be left out (it counts as `false`), spacing and upper or lower case do not matter, and rows in the format used before December 2026 (`Pelé, CF, 99.81, False, Epic, [CF, SS], [AMF]`) are accepted. The file is put back into the tidy form above the next time it is written: special cards first, then Standard, each by position and rating. VS Code does it on save with the Run on Save extension (`scripts/sort_players.py`). A row that cannot be read stops the run, the terminal shows the file name, line number and reason, and the file is left alone. `common/playerfile.py` is the only reader and writer.

### `players/_reserve.csv`

The [reserve list](#reserve-list): the same columns without `recent`, because these players are in no national squad.

```
name, position, rating, card, proficient, semiproficient
Archie Gray, CB, 93.47, Highlight, CMF DMF CB RB, AMF
```

### `squads/<country>.txt`

Drafted by `scripts/draft_gameplan.py`; do not edit it by hand. Contender nations get a first, second, third and fourth squad (later squads exclude cards already used); challenger nations get the first three; backup nations get a first and second squad; reserve nations get one full first squad (starters, substitutes and wildcard). Each squad has a title line, with starters and substitutes side by side, so four squads fit in about 80 lines. Everything below a title is indented, so editors can fold a squad. An empty place says `VACANT`.

```
FIRST SQUAD ═══════════════════════════════════════════════════════════════════════════

  STARTERS                                  │  SUBSTITUTES
  SLOT  PLAYER            POS  RATING  NO.  │  SLOT  PLAYER            POS  RATING  NO.
  CF    Adriano           CF    98.68  #9   │  CF    Romário           CF    98.28  #19
  LWF   Ronaldinho        LWF   99.95  #10  │  LWF   VACANT

  WILDCARD
  WILD  Bebeto            CF    97.56  #16
```

`common/squadfile.py` is the only writer and reader (the next run compares its draft with this file, and the site build reads it), and the log shows the same text.

The formation starts from `CF, LWF, RWF, AMF, CMF, DMF, LB, CB, CB, RB, GK` and switches a slot (e.g. LWF to LMF, CF to SS) only for a higher-tier special card. Full selection and numbering rules are in [`reference/draft_gameplan_rules.txt`](./draft_gameplan_rules.txt).

## Site pipeline

`.github/workflows/site.yml` runs on every push to `main` (and on manual dispatch):

1. Runs `scripts/efootball_build.py`, which reads every nation's player and squad files plus `pes.db`, derives squad history from git, and writes `docs/squads.json`, `docs/players.json` and `docs/history.json`.
2. Resolves player photos (Transfermarkt, then FotMob) and card images, within a per-run request budget, caching results under `data/`.
3. Commits the updated JSON and caches back to `main`, which GitHub Pages serves.

The Players page filters by the club on the card. Standard cards have it in `cache/efhub.jsonl`. For players with an Epic, BigTime or Showtime card, and special cards of players without a current club, the build reads one efHUB page per player, which names the club of each of that player's cards, and keeps it in `data/site_clubs.json` (`cards`). Other Highlight cards are taken to be at the player's current club. Made-up club names are shown as the real club: by `data/club_aliases.json`, by name, or when at least two players with that card club are all at the same real club. A club without a match keeps the name on the card.

A card with no club, or with a national team in its place, uses the player's current Transfermarkt club. The build asks Transfermarkt for 100 players per request, new players first and then those not checked for 14 days, and saves the answers in the same file (`players`). If a site does not answer, the saved clubs are used.

A special card that still has no club (a national-team card of a retired player, for example) uses the club the player was at when the card is set. pesdb names the card's pack with a year, season or day ("Netherlands 1988", "Chelsea B 16-17", "Big Time Belgium 14 Jul '18"), and the Transfermarkt transfer history gives the club at that date. A year means the middle of June, a season the turn of the year, and a day in July counts as 30 June, so a summer tournament belongs to the season before it. The answers are kept in the same file (`past`).

The build asks Transfermarkt's JSON API for the photos, 100 players per request with no limit per run. Only players the API does not answer for are read from their profile pages, up to `EFOOTBALL_TM_LIMIT` per run. On GitHub no Transfermarkt domain serves those pages readably, even through WARP, so the r.jina.ai reader is what reaches them. Its default text output is tried first. For some players that keeps only the match carousel, which got Fernando Chamboco and Fadel Haikal logged as `blocked` on build after build in December 2026, so an unreadable page is asked for again as raw HTML. HTML is not used first because the reader often gets a bot check that way.

Every drop-out in `docs/squads.json` keeps the type (`card_type`) and art (`card`) of the card the player left the squad with. The type comes from the pool file's history, the art from `card_cache.json` or else from the previously published `squads.json`, so it stays after the row leaves the pool file. The player page shows that card for a drop-out even when the pool only has other cards of the player: Gabriel Martinelli's LWF Standard card left Brazil's pool file in December 2026 and the page showed his AMF Highlight card instead. When the pool has a different card at the same position, both are listed and the drop-out feed links to the dropped one (`#/player/<nation>/<player>/<POS>/dropped`). A Standard card at the same position, or a special card of the same type within 1.00 of the rating, counts as the same card re-rated. Without saved art the page shows the player's photo.

Photo misses are logged as `null` (Transfermarkt answered but has no photo; given up after 3, counted in `tm_null` in `data/tm_img_cache.json`) or `blocked` (no route reached the page; retried next run, nothing counted). To settle one by hand, open `https://tmapi.transfermarkt.technology/player/<id>`, which has a `portraitUrl` exactly when the player has a photo. Put a found URL under `transfermarkt` and remove the id from `tm_null`. The FotMob fallback in `data/img_cache.json` (key `<country>|<lowercased name without accents>`) is a name-only search that can pick a namesake, so check its birth date (the `birthDate` in the player page's ld+json) against Transfermarkt's `lifeDates.dateOfBirth`. Search Vietnamese, Korean and Chinese names surname first. A key set to `false` means the player has no photo: the build never searches it again and shows initials. A `null` key is searched again on every build.

Local runs and the hourly matchday job both use `run_workflow.sh` to draft squads and scrape jersey numbers.

## Match schedule

`.github/workflows/matchday.yml` keeps `cache/espn_schedule.jsonl` current and refetches squads after matches. It runs every hour at :20 (and on manual dispatch). Once a week (when the last full refresh, kept under the key `_full_refresh`, is `ESPN_SCHEDULE_FULL_DAYS` (7) or more days old) its first step, `scripts/fetch_next_matches.py --due`, refreshes every nation with a populated players file: the ESPN team id (taken from the caches, or looked up), the newest played men's match and every scheduled match, from the team's ESPN schedule (2 requests per nation) and the scoreboards of the last `ESPN_SCHEDULE_BOARD_DAYS` (8) days, shared by all nations. The scoreboards catch a match ESPN added and played between two refreshes, and that match then counts as the newest played one. Many nations have nothing scheduled until a few weeks before a window; the next refresh adds it. A full refresh takes about 340 ESPN requests and 80 s, and the file is committed only when something changed. Run `python3 scripts/fetch_next_matches.py [<slug> ...]` locally to refresh it by hand.

Failed schedule lookups are retried on the next hourly run. A full refresh that cannot reach any nation fails the schedule check.

The schedule refresh and the refetches live in one workflow so they never run at the same time: both write the schedule file, and GitHub cancels a pending run of a concurrency group when a newer one queues, so two workflows sharing a group could silently drop the weekly refresh.

### Refetch after a match

Manual dispatch takes an optional list of nation slugs to refetch now. Each run handles the matches that have ended:

1. `python3 scripts/fetch_next_matches.py --due` reads `cache/espn_schedule.jsonl` and, apart from the weekly refresh, sends no request unless a scheduled match kicked off between `EFOOTBALL_ESPN_RESULT_DELAY_HOURS` (3) hours and 3 days ago. Only those nations' schedules are fetched again (2 requests each, plus 4 shared scoreboards), which moves a finished match to "latest played" and leaves the next one at the front. It then prints every nation whose cached ESPN squad is older than its newest played match, by the same rule as a local run, at most `MATCHDAY_MAX_NATIONS` (30) per run; the rest wait for the next hour. A check with nothing due takes a few seconds; if only the schedule changed (ESPN had not yet marked the match finished), the schedule is committed and the next hour looks again.
2. For each due nation, one after another: `./run_workflow.sh --refetch <nation>`, in a conda env `pes` built from `requirements.txt`, with Transfermarkt reached through the WARP proxy (`TM_SOCKS_PROXY`, which `jersey_fetch/transfermarkt.py` now passes to curl_cffi and Chromium when it is set). A nation that fails is reported and the others still run; the job fails at the end so GitHub sends a notice. Setting up the env takes about 2.5 minutes. A nation whose ESPN squad all matches rows takes well under a minute, but `--refetch` searches pesdb for every squad player without a row (2 searches each plus the nation's 13 Standard list pages, 6 s apart, and `cache/pesdb_list.jsonl` is not committed), so Jamaica with 21 such players took about 7 minutes in a test run.
3. `python3 scripts/fetch_next_matches.py <nations>` records the match as played and the next one.
4. One commit of `players/`, `squads/`, `pes.db`, `cache/` and `data/`, pushed with the rebase retry of `.github/actions/commit-push`, then `site.yml` is started (a push made by a workflow does not trigger other workflows).

GitHub starts only a few of the hourly runs (15 of about 182 between 6 and 13 December 2026, up to 18 hours apart), so the job does not rely on them to catch a match. After the `refetch` job, the `wait` job runs `python3 scripts/fetch_next_matches.py --next-due <time of the last check>`, which prints when the next match becomes due (kickoff plus `EFOOTBALL_ESPN_RESULT_DELAY_HOURS`, plus a minute) if that is within `MATCHDAY_WAIT_HOURS` (24) hours. It sleeps until then, at most 5 hours because a GitHub job may last 6, and starts `matchday.yml` again; that run refetches what is due or waits on. With no match in that window it ends, and the next hourly run looks again. Counting from the last check keeps a match that became due during a long refetch. Only one `wait` job exists at a time (concurrency group `matchday-wait`, a newer one replaces it), and it does not hold the `matchday` group, so a manual dispatch is never blocked by it. To stop the waiting, cancel the run on the Actions page or disable the workflow. A run shows as in progress while it waits, so the notice about a failed nation arrives when the wait ends.

Matches that end together are handled in one run, one nation at a time, with one commit. Refetches never overlap (concurrency group `matchday`; a run queued behind a long one is replaced by the newest, which recomputes the same list from `main`). Each successful draft records its lineup match ID in `cache/matchday.jsonl`. A failed run restores that nation’s input, database and cache edits to the previous successful checkpoint and marks the nation for retry. The completion record and squad data are pushed together.

Because this job commits `pes.db`, the players files and the caches, pull before running `run_workflow.sh` locally, or a local run and the bot will both change `pes.db`, which git cannot merge.

## Highlight cards of players who moved

`run_workflow.sh` starts each nation with `scripts/prune_moved_highlights.py` (not with `--lineup-only`). It removes a Highlight row from `players/<country>.csv` when the player has left the club on the card, by transfer or on loan. Epic, BigTime, Showtime and Standard rows are never touched by it. The terminal lists the removed rows above the squad changes, and the log also lists the rows it kept or could not decide. `python scripts/prune_moved_highlights.py <country> --dry-run` shows the same without changing the file.

1. **Club on the card.** efHUB's page of a player names the club of each of that player's cards (one request per player, kept for good in `cache/highlight_club.jsonl`; clubs already in `data/site_clubs.json` are reused). A card's club does not change when the player moves. Made-up names are read through `data/club_aliases.json`.
2. **Current club.** Asked from Transfermarkt's JSON API on every run, 100 players per request, so a move counts as soon as Transfermarkt has it. A reserve or youth team counts as its first team. When the two clubs differ, the player's transfer history is read.
3. **National-team cards.** A card that names a nation, no club, or a made-up club without an alias belongs to the club the player was at when the card was released. pesdb's search can be limited by the date a card was added, so one search per player for cards added since the last transfer answers it; only a card from before that transfer needs another. The result is kept for good.
4. **Back from a loan.** When the player has returned from the club on the card to the parent club, the row stays until the transfer window of the parent club's country closes, and is removed from the day after. The deadline is the end of the first registration period that closes on or after the return, from the association's page on inside.fifa.com (kept for `EFOOTBALL_WINDOW_TTL_DAYS`), and at most a year after the return if FIFA has not published one. A loan that becomes a permanent move shows on Transfermarkt as a return and a new transfer a few weeks later; that counts as one stay (Rodrigo De Paul was on paper an Atlético player from 31 December 2025 to 26 January 2026, between his loan to Inter Miami and the transfer, and his Argentina card came out on 8 January).

A row is only removed when both clubs are known. It stays, and is listed as not decided, when a site does not answer, the player has retired or has no club, a goalkeeper's card is linked to an outfield player or the reverse (Brazil's goalkeeper Fábio was linked to the retired right-back Fábio da Silva until an override), pesdb does not list the card, or the row is new: the player must have been through the workflow once, and the card must be in `data/card_cache.json`, which the site build fills. If a made-up club name is read wrongly, add it to `data/club_aliases.json`. A run with nothing new takes about 1 s; a new card adds one efHUB request, and a national-team card of a player who has moved usually one pesdb and one Transfermarkt request.

## Reserve list

`players/_reserve.csv` is for special cards of players no national team has called up yet. Their nation is not recorded, since they may end up playing for another one. After the lineup step of every run (not with `--lineup-only`), `scripts/reserve.py` compares the nation's latest ESPN squad with the list, so the hourly matchday job also calls players up after a match.

1. **Name.** Each player of the ESPN squad is compared with the list by the same rules as [Recent flags](#recent-flags): either name order, initials, small spelling differences. Nothing is requested while no name fits.
2. **Player behind the card.** The card is found on pesdb by name, position, type and rating, and its player on Transfermarkt by club, age, height and nationality. This takes about 40 s per card, once; the answer is kept in `cache/reserve.jsonl`. A card that cannot be identified stays on the list, is named in the log, and is looked up again after 14 days. `python scripts/reserve.py` does this for the whole list ahead of time, and `python scripts/reserve.py "Archie Gray"` for one player. To settle one by hand, add the Transfermarkt id to `data/overrides.json` under `_reserve`; it applies on the next run, also when the card was linked to someone else or not found before. pesdb writes Japanese names surname first and Transfermarkt does not find them that way, so the swapped name is searched as well.
3. **Same person.** The birth dates on ESPN and Transfermarkt must be equal, or Transfermarkt must list the player in that national team. Names alone are not enough: in December 2026 the list's Jamie Gittens (Chelsea) matched Grenada's Jamal Gittens and its Thierno Barry (Everton) matched Guinea's Thierno Barry, both other people.
4. **Highlight cards** go through the [moved-player check](#highlight-cards-of-players-who-moved) first. If the player has left the club on the card, the card is removed instead of called up.
5. **Call-up.** All of the player's cards move from the list into `players/<country>.csv` with `recent` `true`, and the ESPN shirt number is stored. A card replaces a Standard card of the same player at the same position. If the nation already has a special card of the player there, the reserve card stays on the list and the log says so. A card pinned by hand in `data/card_cache.json` is kept.

The terminal lists called-up and removed cards above the squad changes. If a line of the list cannot be read, the run shows it, calls nobody up and leaves the file alone; the rest of the run goes on.

## Standard auto-fill

Special cards are added to `players/<country>.csv` by hand; apart from the Highlight rows and the call-ups above, the workflow never adds, removes or edits non-Standard rows. `run_workflow.sh` runs `scripts/fill_standard.py` after `fetch_game_data.py` and before `prune_unconsidered_standard.py`, so prune deletes any added row that can never be selected as a starter, substitute or wildcard (in every group, reserve included).

1. **Sync existing Standard rows.** Each row is linked to its pesdb card (cached id in `card_cache.json`, else a name match). The rating is set to efHUB's current two-decimal value, which always wins, and the proficient/semi-proficient lists are synced to efHUB's cached positions for the card (compared as sets, so order alone is not rewritten). If the cached card id is gone but the player has another Standard card at that position, the row is relinked to it. Before any pesdb name search, the row is also matched under its Transfermarkt names from the cached profile (display name, full name, and the full name's first given name with each later name: "Kaku" is pesdb's "Alejandro Romero", from "Alejandro Sebastián Romero Gamarra"), then to a card at its position that an earlier run identified as the row's Transfermarkt player ("Tae-hyeon Kim" is pesdb's "Kim Tae-Hyun"). If no name matches, the row is linked to an unclaimed Standard card at its position on the nation list that is an exact copy of the row (same two-decimal rating and position lists) and whose efHUB build fits the row's Transfermarkt player (birth year, foot, height): Tanzania's "Kelvin John" is pesdb's "Kelvin Pius", from his full name Kelvin Pius John. Exactly one card must qualify, and this is tried before any removal, so a card renamed in the game data is relinked instead of its row being deleted. A row whose card is missing from its position list is checked after the other rows, once the lists of all the file's positions are in, so a card moved in an update (Sallai RMF → RB) is found without name searches. A cached card that turns up at another position where a different row already holds it is a leftover duplicate link, not a move: the row looks for its own card instead. A row is removed only when the player has no Standard card at that position (checked with a cross-nationality name search) and its old card is listed as unavailable on pesdb; a card that can't be found at all is treated as a name mismatch and reported, never removed, as are unmatched or ambiguous names.

   Cards also become unavailable between the game versions pesdb lists: Brazil's Gerson (CMF) and David Luiz (CB) Standard cards were listed unavailable after 6.2.0 (they are not in its removed or transfers lists), but the lists cached on 2026-12-04 still held them, so every sync until the next listed version marked both rows ok. Konami's v6.2.1 patch came out on 2026-12-17 and pesdb's Updates page did not show it that day, so the version check alone would have kept the old lists. Every game version since late 2025 shipped on a Thursday, so a cached pesdb list or name search is fetched again when it was fetched before the most recent Thursday (00:00 local time, `gamever.weekly_cutoff`), even if the game version is unchanged.
2. **Find slots that got worse.** The draft is simulated in memory and compared with `squads/<country>.txt` on disk, slot by slot (starters and substitutes of every squad), using the drafter's own priority for each slot type. A slot got worse if its occupant ranks lower, ranks the same with a lower rating, or the slot went from filled to `VACANT`. Wildcards are compared in order by rating. Slots a Standard card could still improve are searched too, as upgrade targets: `VACANT` slots, slots held by a Standard card, substitute slots held by a non-Standard card playing a proficient/semi-proficient position or an `SS` on a wing, and wildcards. Starters and wildcards held by non-Standard cards are skipped, since Standard cards can't beat them (wildcards go by rating: special cards are rated 90+, and no Standard card reaches 86).
3. **Search.** For each worse slot, the nation's pesdb Standard cards (`availability=standard`) at the slot's position are walked from the highest OVR down; wildcard searches use all positions. GK targets skip the proficient and semi-proficient tiers as long as no outfield card in the efHUB cache or in `game_data` lists GK among its positions (none did in December 2026, so those tiers could only return empty lists). The direct GK search always runs, and the tiers come back by themselves once such a card appears. Tiers below the slot's current occupant are skipped. Cards are read only as far as the walk gets: a position list the run already holds in full (the sync reads most of them) is used as it is; otherwise pesdb is asked for the list sorted by OVR (`sort=overall_rating`), one page at a time, and the pages already read are cached until the next game update (pesdb's Updates page names the current version; one check per hour) or the next Thursday, whichever comes first and replayed before pesdb is asked for more (a partial list never counts as proof that a card is missing). The proficient and semi-proficient tiers ask pesdb only for the nation's other main positions that play the slot: for LWF, every `pos[]` but LWF with `lwf[min]=2`, or `lwf[min]=1` for semi-proficient, where efHUB's positions then drop the proficient ones. Cards already in the file are skipped. A higher-rated card of a player who already has a Standard row replaces that row only when the swap leaves no slot worse: a winger card can miss the squad where the player's midfield card held a bench spot. A card whose own position changed in an update always replaces its row. A card's position is efHUB's registered main position (the first entry of its cached positions) whenever that differs from the cached pesdb list: pesdb lists fetched on the release day of an update can still show the old position (Maxim De Cuyper's Standard card moved from LB to LMF in 6.2 while the cached LB list still held it), and the sync moves the row to efHUB's position. Before any Transfermarkt request, each candidate is pre-screened at OVR + 0.99 with a unique number, then at its exact efHUB rating. If even the best case isn't selected in the target's squad or an earlier one, the search stops, since lower cards can't do better. If the best case is selected for a different slot (for example an earlier squad's bench), the card is still checked at its exact rating and skipped if that misses the target too, and the walk goes on: a card that is too good for the target says nothing about the cards below it. A candidate also needs national-team numbers from Transfermarkt. The search stops at the first card that makes the squad in the target slot itself; a card landing in a different section is kept and the walk goes on, since the target slot is still open. Other cards at the target's positions with the same whole-number rating and numbers are added too, and tried cards with numbers are kept (prune decides). A tier stops as soon as a card's best case isn't selected at all (other slots get their own searches); a card that reaches the target in its best case but whose exact rating lands in a different slot is added as a bonus.
4. **Rounds.** A card added late can free a jersey number or change a bench slot that an earlier target already gave up on (Algeria's Titraoui, Belkebla and Zerrouki only became selectable after the other additions), so when the queue empties and the round planned any row, the worse slots and upgrade targets are computed again against the updated draft and searched. Rounds repeat without a fixed limit until a round adds or relinks no row or produces no new targets. Replacing a row planned earlier in the run with a higher-rated card of the same player counts as a change, so the round after it still runs. Each card is only added or relinked once, targets are deduplicated, and slots whose occupant did not change are not searched again, so a single run continues until the draft and search queue settle.
4. **Knock-ons.** After each added card, any slot it made worse becomes a new search target. Worse-slot targets and upgrade targets are told apart in the run's dedup key, so a knock-on on a slot that also had an upgrade search is still searched.
5. **Squad players with a card of another nationality.** A player who switched national teams often keeps his old nationality in the game: Czechia's Ryan Naderi has a Germany Standard card, and Gabon's Henrick Do Marcolino a France one, so neither is on his nation's pesdb lists. Every player of the nation's latest ESPN squad with no row in the file is looked up by name (each name of two or more full words, accents and case ignored) among the Standard cards in every cached pesdb list and name search, at no extra request (`cardfetch.cards_named`). A card on the nation's own list is left to the normal walk, and a card whose latest sighting is on an unavailable list is dropped. The rest join the walk at their position like any nation card and go through the same pre-screen, efHUB rating and Transfermarkt check, so they are added only when the Transfermarkt player matches the card (club, age, height) and has senior numbers for this nation. The run lists them as "squad players with a Standard card of another nationality". A nation with no Standard cards of its own still searches them: the early stop for a nation without cards ("no Standard cards on pesdb") applies only when there are none. Such a card never goes through the national-team card rule (a card with no club on efHUB is the nation's own national-team card, so an identical name on the national squad page is enough): a card without a club from another nation is that nation's national-team card. The UAE's ESPN squad has Sharjah's forward Ousmane Camara (176 cm), and Angers' centre-back Ousmane Camara (197 cm) has a club-less Mali card, which that rule matched to the UAE forward and his number 26. In December 2026 this added Naderi to Czechia (Transfermarkt 654257, #9), while Guinea's ESPN "Thierno Barry" and "Mohamed Soumah" were namesakes: the France cards belong to Everton's Barry, whose only national caps are for France's youth teams, and to a 20-year-old at Boulogne, so both got "no numbers". The sync keeps such a row through its cross-nationality name search, which finds the cached card outside the nation list. Only cards that some cached list or search has seen are found, so a player whose old nation's lists were never read that deep is caught once they are.

New rows are written with the Transfermarkt name (`recent` is copied from the player's other rows, or else matched against the nation's latest ESPN squad as in [Recent flags](#recent-flags), and the in-memory draft that decides the search uses the same flag and the ESPN shirt number), `card_cache.json` is seeded with the card, and the file is sorted and reloaded into `pes.db`. If a site blocks or rate-limits the run, unfinished targets go to `cache/standard_pending.jsonl` and resume next run.

Data sources:

- **pesdb.net**: the current Standard card list per nation and position (id, name, position, OVR).
- **efhub.com**: the two-decimal rating, computed with efHUB's own formula from the stats on the player page, plus proficient/semi-proficient positions. Refreshed when pesdb's OVR or position changes, when the entry was fetched before the latest game update, or when a cached entry has no positions yet.
- **Transfermarkt** only, for national numbers: the id comes from `MANUAL_ID_OVERRIDES`, otherwise from a `pes.db` player with the same name and Transfermarkt numbers for the nation, the nation's squad pages (see licence-free names below), Transfermarkt's quick search, or a web search. A quick-search hit whose name shares only the surname and the first initial with the card ("Callum Jones" / "Curtis Jones") needs a club match; if the full-name quick search fails (connection trouble), the lookup stops there instead of trying surname-only searches, and the card is retried next run. A hit from a one-word search (a single name part) whose name shares only a given name with a two-word card name, and whose display and full names lack every later word of the card name, is refused even at the same club: Brazil's "Vitor Figueiredo" (Palmeiras, 20, 173 cm) was matched to Vitor Roque (Palmeiras, 21, 174 cm) through the search "vitor" and added with Vitor Roque's number 26; he is Transfermarkt's "Figueiredo" (Vitor dos Santos Figueiredo). Hits from a multi-word search are exempt, since Transfermarkt matched every word ("kelvin pius" finds Kelvin John, whose profile shows no full name). Every id not from an override is accepted only if the Transfermarkt player's current club matches the card's club on efHUB; a mismatch moves on to the next candidate, and an unknown club on either side is not accepted. Existing `pes.db` jersey rows are reused only if they came from Transfermarkt (not ESPN seeds). "No numbers" is cached until `--rescrape`; a player whose national career (Transfermarkt's JSON API) has no senior call-up for the nation gets "no numbers" without loading the shirt-number page. A card no source identifies is searched again only after `EFOOTBALL_TM_NOTFOUND_RETRY_DAYS` (unless a site failed during the search, in which case it is retried next run); within a run every card and player is looked up once. An all-candidates club mismatch is retried after `EFOOTBALL_TM_REJECT_RETRY_DAYS`.
- **Club squad pages** are the last identity route: the card's efHUB club is looked up with Transfermarkt's club search, preferring a club in the card's own nation (Transfermarkt's search for "Al Shorta SC" returns only the Syrian club; Iraq's Al-Shorta is found by a second search on the club's core word, "Shorta", which also finds youth teams such as "Al-Muharraq SC U19"). Real club names that differ completely from Transfermarkt's go in `club_aliases.json` ("Air Force Club" is Al-Quwa Al-Jawiya). On the first-team and youth squad pages, a player matches when a name word agrees, written out or by its consonants (vowels dropped, doubled letters merged: "Abdulkareem Diara" is "Abdoul Karim Diarra", "Rashid Mjeran" is "Rashid Mejairan", "Ramadan Sadeeq" is "Sipan Sediq"), and the age agrees within a year. If no name agrees, a player is taken only when exactly one player of the squad has the card's birth year and main position and a height within 3 cm, and then only if that name is a single nickname (Colombia's "Carlos Rentería" is listed as "Neneco") or shares a part with the card's ("Mohammad Al-Rashidi" is "Mohammad Frieh", but "Mansour Al Balushi" is not "Amadou Niang"). Either way the club and age must pass the identity check. Club-search results are cached per club and nation.
- **Clubs of players already in the file** come from the cached profile, else from the nation's squad pages fetched within `EFOOTBALL_TM_CLUB_TTL_DAYS` (they show each player's current club), and only then from the player's profile page.
- **Age-only identity needs a plausible height**: a name and age match without a club match (loans, made-up or renamed clubs) is refused when the card's height and the Transfermarkt profile's differ by more than `identity.HEIGHT_TOLERANCE` (7 cm). Portugal's Standard "Vítinha" (Genoa, 178 cm) was attached to PSG's Vitinha (170 cm) because both are 26 and only the age was checked. A club match still decides on its own.
- **Identity check by club** in the sync: ambiguous or weak name matches are settled by comparing each card's efHUB club with the row player's Transfermarkt club, relinks need a club match, and a row with no cached card id and no Standard card is removed when an unavailable card with the same name and position (and a matching club, when known) is found. Candidates whose efHUB age conflicts with the row player's Transfermarkt birth date are refused before the match is retried, so a same-name player of another age never leaves the row unresolved. Refused candidates do not block the removal of a row whose old card is listed unavailable or was re-issued as a data-only card; they are reported with it.
- **Refused candidates in the sync**: a candidate card is refused, and the sync goes on to its next source and finally to the removal check, when the identity check says no outright: an age conflict, a club mismatch with heights more than `identity.HEIGHT_TOLERANCE` apart, a goalkeeper against an outfield player, or a made-up club already tied to a different real club (by an alias or by club matches of other identified players) when the card's name is not exactly the row's name or its pesdb alias. Brazil's Alisson Santana (Transfermarkt display name "Alisson", at Shakhtar Donetsk) lost his Standard card in December 2026 and was relinked to "Alysson", a 20-year-old at "Aston RB", which three other identified players tie to Aston Villa; the row is now removed instead. A plain club mismatch with a fitting age and height is still accepted, since card clubs lag behind transfers and loans, and an exactly named card keeps that allowance even against a tied club, so a re-issued card that still shows the old club is not refused. Before this, only an age conflict was refused; any other "no" ended the row as unresolved and blocked its removal.
- **Name matching**: two two-word names with the same surname match only when the first names are alike (the same word, an initial, a prefix or short form, a small typo, or the same sound). Sharing an initial is not enough, so "Douglas Luiz" is not "David Luiz" and "Lautaro Martínez" is not "Lisandro Martínez". A one-word row such as "Gabriel" matches a longer card name ("Gabriel Pereira") only when the row player's full Transfermarkt name agrees.
- **Placeholder clubs**: efHUB's "Event Team" clubs (like "Dream Team") are treated as an unknown club, never learned as a club alias.

### Data-only cards (licence-free names)

The game data holds a second card for players Konami has no licence for, under a made-up name: "Damon Smyth" is Martin Boyle, "Graem Pretty" is Harry Souttar, "Homer Steel" is Kusini Yengi's old card. The game never offers these cards for selection. efHUB shows them with no club, a GP price of 0 and level cap 1 (`efhub.data_only`); real cards may lack one of the three (Mathew Leckie has no club, Craig Goodwin costs no GP) but not all of them.

- The search skips a data-only card as soon as its efHUB entry is read, before any Transfermarkt request, and never adds or relinks one.
- The sync removes a row linked to a data-only card. When a row's card is gone, nothing on the nation list or in a name search carries the row's name, and an unclaimed data-only card at the row's position is an exact copy of the row (same two-decimal rating and position lists) or has the efHUB fingerprint of another card of the player, the row is removed instead of being left unresolved (Adam Taggart's card became "Byron Chilton").

### Identifying cards on Transfermarkt without searching

`scripts/identity.py` matches cards to players with Transfermarkt's national-team squad page for each of the last three seasons (`kader/verein/<id>/saison_id/<year>/plus/1`, a few requests per nation, cached). Each page lists every call-up with birth date, height, foot and position, so most cards are named there outright and need no quick search. A name match on a squad page is not taken on the name alone: the player's Transfermarkt club must match the card's club, and the squad page's position and height must not contradict the card (a goalkeeper of 197 cm is not a 188 cm centre-back, so "João Victor" is not John Victor). When the club cannot confirm (the card has no club, or a made-up or differently written one), the match is still taken if the age agrees and the height is within 3 cm with a fitting position; otherwise the card goes on to the other routes. Cached name matches without club evidence are checked again on the next run. A card whose name Transfermarkt spells differently is matched by attributes once a full-name quick search finds nobody: efHUB's age is its fetch year minus the birth year, so the birth year must match exactly, the foot and a position must fit, and the height must be within 7 cm (Transfermarkt and the game disagree by up to 6 cm, so height never breaks a tie). Exactly one player must fit, and if that player has another card its efHUB fingerprint (age, height, weight within 2 kg, foot, weak foot) must agree. A squad-page fingerprint match also needs the player's current Transfermarkt club to match the card's efHUB club: birth year, foot and height alone picked the wrong call-up in big squads (pesdb's "Li Ke" is Nico Yennaris, not Qiuming Wang; Iraq's "Mujtaba Muhsen" is not Alai Ghasem). Cached fingerprint identities without a club verdict are re-checked against the club before use, and a failing one is searched again.

A card with no club on efHUB is a national-team card: in December 2026, 295 of the 299 identified ones belonged to players with numbers for that nation, against 9–57% (by group) of cards with a club. Such a card is therefore looked up on the nation's squad pages first, without comparing clubs or heights (`identity.national_card_player`):

1. The name and the age (within a year) agree. One-word names and initials count too, but then the position must fit. Namesakes are separated by identical name, birth year and position, in that order.
2. If nobody of that age has the name, the only player with the identical full name is taken although the age differs (Tebogo Kopelang is 24 in the game and 26 on Transfermarkt).
3. If nobody has the name, the only player who shares a name word of at least four letters, the birth year and a fitting position (secondary positions count) is taken ("Gatito Fernández" is Roberto Fernández). Doubled letters and split words count as the same word ("Abu Agla" is Abuaagla).

None of this applies to cards with a club, where the third rule would be wrong in about 5% of cases. For those, the height is not compared once the club matches, and a quick-search hit with the same full name at the same club is accepted even if the age differs, unless another hit of that search fits better. Refusing it sent such cards on to the club squad page, where one shared name word linked "Luis Jeiner Moreno" to Eber Moreno.

A card with the fingerprint of a card of a known player of the nation is that player, unless the two cards' efHUB clubs clash: two real clubs that differ, or two made-up Konami clubs with different place names ("La Fortaleza RA" and "Bogota AB" are different players with the same build). A made-up club against a real one, or a missing club (data-only cards), decides nothing. Two selectable cards (neither data-only) must also share a name word, written out or by consonants: Konami gives many young players the same placeholder build (170 cm, 70 kg), so Bahrain's "Ameer Mahyoub" and "Mohammed Al Yaqoob" share a fingerprint without being one player. A cached twin identity whose clubs now clash, or whose two selectable cards have unrelated names, is dropped and the card is identified again.

When no rule can confirm a player the evidence supports (a placeholder birth date on Transfermarkt, a wrong age in the game data, a player loaned away from the card's club), the id goes in `MANUAL_ID_OVERRIDES` in `jersey_fetch/constants.py`, keyed by the card's pesdb name. `scripts/fetch_game_data.py` reads the same table (through `jersey_fetch/storage.py`) when it loads the players file into `pes.db`, so the override also decides which player a row resolves to when an old and a new player share a name. `data/overrides.json` is read only by the site build. The same applies when a row is linked to the wrong player: Venezuela's "Cristian Cásseres" card (age 26, Toulouse) was linked to his father (born 1977) and drafted with the father's 1998–2005 numbers until an override pointed it at Cristian Cásseres Jr. A player confirmed on another site but with no Transfermarkt page gets `"player_id": None` with an `espn_id`: the card then counts as identified with no national-team numbers, without any searching, so it no longer shows as unresolved (Bahrain's Ibraheem Sanad and Ameer Mahyoub, both on ESPN only). An override keyed by name applies to every card of the nation with that name, so it is not taken for a card that is plainly someone else: a club clash together with an age conflict or a height gap, or, when no club confirms it, an age gap of more than 10 years (`OVERRIDE_AGE_GAP`). Brazil's `denilson` override (7660, the 1990s winger, retired, now 49) was given to a 25-year-old Standard "Denilson" CMF card of Mirassol, which then went into the squad with the winger's numbers 10/11/17/18/19/20; a retired player has no club, so the club check alone never caught it. Smaller age gaps without a club stay allowed, since overrides exist for wrong ages in the game data and placeholder birth dates. An id override replaces the card's cached verdict in `cache/standard_tm.jsonl` unless that verdict already names the same player, so a new override takes effect on the next run instead of after `EFOOTBALL_TM_REJECT_RETRY_DAYS` or `EFOOTBALL_TM_NOTFOUND_RETRY_DAYS` (Brazil's "Gerson" DMF card at Tai Po, an override keyed by position so the other Gerson's CMF row is untouched, had been cached as unresolved because Transfermarkt names the club "Tai Po", not "Tai Po FC").

Preview: `python scripts/fill_standard.py --dry-run <country>` prints every planned add, remove, rating update and search, with request counts per site. It leaves the players file, `card_cache.json` and `game_data` alone, but still fills the site caches, stores Transfermarkt lookups for candidates in `cache/standard_tm.jsonl` and records unfinished targets in `cache/standard_pending.jsonl` (marked `dry_run`); the next run resumes them.

## Recent flags

`scripts/fetch_number.py` (the second step of `run_workflow.sh`) rewrites the `recent` column on every run, not only with `--refetch` or `--lineup-only`.

- **Latest squad**: the same match `--refetch` uses: the roster of the nation's most recent completed ESPN match (or the one `--game-index` / `--gameid` picks), as listed, with no merging of other matches. Women's matches are skipped (ESPN files some under the men's team, and the team lookup now refuses a women's team whose slug is `<nation>_women` or whose league is a women's competition such as `fifa.wwcq`; Uzbekistan resolved to the women's team 20908 instead of 2570), and when the latest match lists no players for the nation every row is set `false`, as `--refetch` does (15 nations as of 2026-12-05: Afghanistan, Bangladesh, Brunei, Chad, Hong Kong, India, Lebanon, Malaysia, Mongolia, Oman, Palestine, São Tomé and Príncipe, Suriname, Turkmenistan, Vietnam). A match that lists only the starting XI is used as it is, as `--refetch` does.
- **Cache**: the squad, the ESPN team id and the players' ESPN roles are cached in `cache/espn_lineup.jsonl`, keyed by nation, including a latest match with no players. The cached squad is reused until `cache/espn_schedule.jsonl` (see Match schedule) shows a newer match that has ended: one that kicked off at least `EFOOTBALL_ESPN_RESULT_DELAY_HOURS` (3) hours ago, is not the cached match, and kicked off more than that long before the squad was fetched. The next run then fetches once (about 6–20 s and 17–40 ESPN requests, most of them a 14-day scoreboard scan and one role lookup per substitute), and every later run reuses that until the following match ends (about 0.03 s, no ESPN requests). The cached line says what it is waiting for: "next match 2027-03-27", "no next match on ESPN yet", or "no schedule entry" for a nation the weekly job has not seen (its squad is reused, or fetched if there is none). `--refetch`, `--lineup-only`, `--game-index` and `--gameid` always fetch again; an entry fetched for an older match (`--game-index`, `--gameid`) is reused by `fill_standard.py` in the same run but never by a later plain run. If ESPN fails, the cached squad is used.
- **Matching, first pass**: the existing ESPN matcher compares each squad player with the players-file names (initials, either name order, family name first, small spelling differences), plus `PLAYER_NAME_ALIASES` and `ESPN_EVENT_PLAYER_NAME_OVERRIDES` in `jersey_fetch/constants.py`. `PLAYER_NAME_ALIASES` is keyed by nation slug and now also applies to nations whose ESPN label differs from the slug (`ir-iran`, `china-pr`).
  Surnames are held to a stricter edit rule than given names: two edits are allowed only when the surnames are 7+ letters or differ only in vowels and doubled letters ("Lasheen"/"Lashin", "Zhir"/"Zouhir"), otherwise one. ESPN's "Pape Diop" is not Pape Diong (Westerlo, 20), which two edits had matched, hiding Strasbourg's Pape Demba Diop. A check over every cached ESPN squad (149 nations) changed only Senegal's flags.
- **Matching, second pass**: squad players still unmatched are compared only with rows still unmatched, and a pair must be unique both ways:
  - the same name apart from hyphens and apostrophes ("Amjad Al Harthi" is "Amjad Al-Harthi") matches outright;
  - otherwise, under another name of the row's own player (the Transfermarkt display and full name from the cached profile, plus the first given name with each later name, the official name in `pes.db`, the pesdb card names identified as that player in `cache/standard_tm.jsonl`, the pesdb name in `data/card_names.json`), or when every word of one name appears in order in the other and the first names agree ("Moses Atede" is "Moses Atede Jona", "Mohamed Cherif Haidara" is "Mohamed Haidara"), with the ESPN position group fitting the row;
  - a one-word row name may match a closely spelled word of the ESPN name ("Kelliano" is "Manuel Keliano").

  Except for the identical-name case, Transfermarkt must confirm the player, from cached data only: the ESPN shirt number is one of his national numbers (in `pes.db`, the cached national squad pages or his national career), or, when ESPN or Transfermarkt has no number to compare, he is on the nation's Transfermarkt squad page for this or last season or a current national player. Numbers that disagree reject the match (Iraq's "Hussein Ali", #2/#3, is not ESPN's "Hussein Ali Al-Saedi", #9), and a one-word match needs the number to agree. Given names must agree, so brothers stay apart: Australia's Kasey Bos is not Jordan Bos, and Diesel Herrington is not Lucas Herrington.
- **Hints**: a squad player with the same first name, position group, surname initial and a Transfermarkt number of an unmatched row is reported as a hint and left `false`. If it is the same player, add a `PLAYER_NAME_ALIASES` entry (Equatorial Guinea's Esteban Orozco, born Esteban Obiang Obono, and Qatar's Homam Al-Amin, full name Homam Elamin Mohamed Ahmed, were added this way).
- **Output**: the run prints how many squad players matched, each second-pass match with its evidence, unconfirmed matches, hints, which rows changed to `true` or `false`, and the squad players with no row. `EXCLUDE_FROM_ESPN_RECENT` still forces a name to `false`.
- **Rows added by the Standard search** get `recent` from the player's other rows, or else from the same matching against the cached squad, confirmed with the card's Transfermarkt numbers. The in-memory draft that decides whether a card makes it uses that flag, and prune judges the row the same way. The search itself has no cross-run memory of its verdicts, so a flag change that opens or closes a slot for a Standard card is picked up on the next run.
- **Numbers**: a player marked `recent` also gets the shirt number of that match as jersey row 0 in `pes.db` (season of the match, e.g. `2026`), above the Transfermarkt history, because the draft locks a recent player's first number. It replaces the row of an older match. Every run does this, and so does the Standard search for the rows it adds (in the in-memory draft and when it writes them). If ESPN lists no number for the player, the Transfermarkt numbers stay as they are; a player with no stored numbers is left for the Transfermarkt fetch. Only `--refetch` removes the row of a player who is no longer `recent`.
- **New players**: squad players with no row are looked up on pesdb only with `--refetch`.

## Card images

Card art comes from efHUB, found through pesdb.net's player search by name and main position, and is cached in `data/card_cache.json`. The site falls back to the player photo, then initials.

- Existing rows follow the as-of-date rule: a special card is the newest matching card as of the date the row's current rating first appeared in git history.
- Rows added or edited after 2026-11-23 take the newest card of that type for that player and position.
- `Standard` matches the card whose OVR equals the whole-number part of `RATING` (nearest card if none is exact, marked approximate).
- `Epic` and `BigTime` are interchangeable; `Showtime` matches Show Time cards.
- `Highlight` covers both Highlight and Trending cards.
- Automatic special-card picks are `likely` until the user confirms them; confirmed picks and all Standard cards are `confirmed`. Each cached card records the rating it was picked for. When a special card's row changes rating, the card is looked up again ahead of other lookups, even if confirmed, using the newest-card rule. Earlier rejections are cleared, and a different card comes back as `likely`. Otherwise confirmed cards are never looked up again. Changing a row's card type or position makes it a new row.

If the name search finds nothing, the lookup searches pesdb by the player's nationality, position and (for Standard) exact OVR, then matches names loosely: a shared surname or given name, transliteration variants (ch/č, zh/j, kh/x), double letters, either name order, or a nickname prefix (Miguelito/Miguel). A Standard card is also tried at any position if the full name matches. Players no rule can match go in `data/card_names.json` (country → name in the players file → name on pesdb).

Try one lookup: `python3 scripts/cardfetch.py "Thierry Henry" CF Epic 100.03` (add a country slug such as `france` as a fifth argument to enable the nationality fallback).

## Running locally

Setup: `conda create -n pes python=3.11 -y && conda activate pes && pip install -r requirements.txt && python -m playwright install chromium` (`run_workflow.sh` activates the `pes` env; override with `ENV_NAME`).

```bash
./run_workflow.sh                       # every nation
./run_workflow.sh france germany        # specific nations
./run_workflow.sh backup                # a whole group
./run_workflow.sh --lineup-only france  # refetch the ESPN lineup; refresh recent and seed numbers only
./run_workflow.sh --refetch france      # refetch the lineup + reseed numbers; scrape new players
./run_workflow.sh --rescrape france     # full Transfermarkt re-scrape (slow)
python3 scripts/draft_gameplan.py france  # redraft from existing pes.db data
python3 scripts/efootball_build.py        # rebuild the site JSON
```

A nation whose players file has no rows runs every step like any other. If its drafted squad is empty and pesdb lists no Standard cards for it, the search ends after that one list and the squad is written with every slot `VACANT`.

`run_workflow.sh` writes each run to a timestamped `logs/workflow-*.log` file, removes workflow logs older than three days, and prints only changed squad places with their before and after values in the terminal, below any Highlight cards removed and reserve cards called up. Those scripts hand their lines over in the file named by `EFOOTBALL_WORKFLOW_REPORT` (`common/report.py`), which `run_workflow.sh` sets.

With `--refetch` or `--rescrape`, ESPN squad players who match no row in the players file are looked up on pesdb; if they have a Standard card, a row is added with `recent` `true` and the efHUB rating before the Transfermarkt loop runs (players without one are skipped and logged). `--rescrape` also clears that nation's cached Transfermarkt results in the `standard_tm` table, negatives included. `--lineup-only` adds nothing.

`--game-index N` uses the Nth most recent match. If Transfermarkt shows a bot check, rerun with `TRANSFERMARKT_INTERACTIVE=1` to verify in a browser window. Shell completion for nation names is in `completions/` (zsh and bash).

## Viewing the site

GitHub Pages serves `docs/` from `main`. To preview locally, run `python3 -m http.server -d docs 8000` and open http://localhost:8000.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `EFOOTBALL_CARD_LIMIT` | `150` | Card lookups per build run |
| `EFOOTBALL_CARD_DELAY` | `6` | Seconds between card requests |
| `EFOOTBALL_CARD_TTL_DAYS` | `7` | Days before a missed card lookup is retried |
| `EFOOTBALL_CARD_TYPES` | `all` | Card types to look up: `all`, `special`, `standard` |
| `EFOOTBALL_CARD_NEWEST_AFTER` | `2026-11-23` | Rows changed after this date take the newest card |
| `EFOOTBALL_TM_LIMIT` | `23` | Transfermarkt profile pages read for photos per build run, when the JSON API does not answer |
| `EFOOTBALL_SITE_CARD_LIMIT` | `20` | Players whose special cards' clubs are looked up on efHUB per build run, and cards dated on pesdb |
| `EFOOTBALL_SITE_CLUB_LIMIT` | `1500` | Players whose club is looked up per build run |
| `EFOOTBALL_SITE_CLUB_TTL_DAYS` | `14` | Days before a player's club is looked up again |
| `TRANSFERMARKT_INTERACTIVE` | unset | `1` opens a browser for Transfermarkt verification |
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
| `ESPN_SCHEDULE_BOARD_DAYS` | `8` | Days of ESPN scoreboards `fetch_next_matches.py` scans for matches missing from team schedules |
| `MATCHDAY_MAX_NATIONS` | `30` | Most nations `matchday.yml` refetches in one run |
| `MATCHDAY_WAIT_HOURS` | `24` | How far ahead a `matchday.yml` run waits for the next match to become due |
| `ESPN_SCHEDULE_FULL_DAYS` | `7` | Days between full schedule refreshes in `fetch_next_matches.py --due` |
| `TM_SOCKS_PROXY` | unset | `host:port` of a SOCKS5 proxy for every Transfermarkt request (set by the WARP action on GitHub) |
| `EFOOTBALL_CACHE_DIR` | `cache/` | Where the scraper caches live |
| `EFOOTBALL_DEBUG_HTML` | unset | `1` saves Transfermarkt pages with no national numbers under `debug_html/` |
| `EFOOTBALL_WINDOW_TTL_DAYS` | `14` | Days a FIFA association's transfer window dates are reused |
| `EFOOTBALL_UNDATED_RETRY_DAYS` | `14` | Days before a Highlight card pesdb does not list is dated again |
| `EFOOTBALL_WORKFLOW_REPORT` | set by `run_workflow.sh` | File that collects the removed and called-up cards shown in the terminal |
| `SQUAD_SIM_DB` | `pes.db` | Database used by `scripts/squad_sim.py` when run directly |

## Scripts

- `scripts/efootball_build.py`: builds the site JSON, photos, card images, and squad history.
- `scripts/draft_gameplan.py`: drafts a nation's squad(s) into `squads/<country>.txt`.
- `scripts/fetch_number.py`: refreshes the `recent` column from the cached latest ESPN squad (`jersey_fetch/lineup.py`) and loads Transfermarkt jersey history into `pes.db`.
- `scripts/fetch_next_matches.py`: records each nation's latest played and scheduled ESPN matches in `cache/espn_schedule.jsonl` for every nation (or the given slugs); with `--due`, as run hourly by `matchday.yml`, refreshes the whole schedule once a week and otherwise only nations whose match just ended, then prints the nations whose squad needs a refetch; with `--next-due <epoch>`, prints when the next match after that time becomes due.
- `scripts/fetch_game_data.py`: loads `players/<country>.csv` into `pes.db`.
- `scripts/reserve.py`: finds reserve-list players in a nation's ESPN squad (called by `fetch_number.py`); run alone, it identifies the cards on the list (all, or the names given).
- `scripts/history_files.py`: reads players and squad files of any age, old text formats included, for the site build.
- `scripts/update_ranking.py`: updates `data/ranking.json` from FIFA and prints the nations whose group changed (run daily by `ranking.yml`).
- `scripts/prune_moved_highlights.py`: removes Highlight rows of players who left the club on the card (`--dry-run` only lists them).
- `scripts/prune_unconsidered_standard.py`: removes Standard rows that can never be selected.
- `scripts/fill_standard.py`: syncs Standard rows with pesdb/efHUB and adds Standard cards for slots that got worse; the work is done in `scripts/standard/` (see Code structure).
- `scripts/efhub.py`: efHUB two-decimal rating and positions for a card id (`python scripts/efhub.py <card id>`).
- `scripts/standard_numbers.py`: Transfermarkt id and national numbers for pesdb Standard cards; `<country> --clear` drops the nation's cache.
- `scripts/squad_sim.py`: in-memory draft simulation and worse-slot check against `squads/<country>.txt` (built on `gameplan.snapshot` and `gameplan.compare`).
- `scripts/cardfetch.py`: card lookup and matching against pesdb.net.
- `scripts/cachedb.py`: the JSON-lines cache store under `cache/`; `python scripts/cachedb.py --migrate` moves the cache tables of an older `pes.db` into it.
- `scripts/gamever.py`: the current game data version from pesdb's Updates page; pesdb lists and efHUB ratings fetched under an older version are refetched. An entry without a version tag is dated by its fetch day, and a fetch on an update's release day counts as the version before it (pesdb publishes the new data during that day), so it is refetched.
- `common/runlock.py`: the workflow lock (`.workflow.lock`). `run_workflow.sh` holds it for each nation's seven steps, and each script takes it when run alone, so two workflow runs (for example `backup` and `contender` in two terminals) take turns per nation instead of overwriting each other's `pes.db` rows and caches; the waiting run prints which run holds the lock.
- `scripts/identity.py`: matches cards to Transfermarkt players from national squad pages and efHUB fingerprints.
- `scripts/tmfetch.py`, `scripts/imgcache.py`: Transfermarkt photo fetching and cache.
- `scripts/siteclubs.py`: finds the club shown for each card on the site (the club on the card, else the player's current club).
- `scripts/sort_players.py`, `scripts/prune_db.py`, `scripts/merge_json_conflict.py`: maintenance (sort player files, drop orphaned DB rows, merge JSON conflicts).

## Code structure

`run_workflow.sh` runs six scripts per nation while holding the workflow lock. Each script is a thin command-line layer over modules that do one job each:

| Step | Script | Work done in |
|---|---|---|
| 1 | `scripts/prune_moved_highlights.py` | removes Highlight rows of players who moved, before anything else reads the players file |
| 2 | `scripts/fetch_number.py` | `jersey_fetch/run.py` (orchestration), `jersey_fetch/lineup.py` and `espn.py` (latest ESPN squad, `recent`), `scripts/reserve.py` (call-ups from the reserve list), `jersey_fetch/transfermarkt.py` and `discovery.py` (Transfermarkt ids and numbers), `jersey_fetch/storage.py` (players and jersey tables, manual overrides) |
| 3 | `scripts/fetch_game_data.py` | reads `players/<country>.csv` and replaces the nation's `game_data` rows |
| 4 | `scripts/fill_standard.py` | `scripts/standard/` |
| 5 | `scripts/prune_unconsidered_standard.py` | `gameplan.squads.draft_squads` with a candidate observer |
| 6 | `scripts/draft_gameplan.py` | `gameplan.squads` and `gameplan.render` |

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

External services sit behind `scripts/cardfetch.py` (pesdb), `scripts/efhub.py` (efHUB), `scripts/standard_numbers.py` with `jersey_fetch/transfermarkt.py` (Transfermarkt) and `jersey_fetch/espn.py` (ESPN). Each paces its own requests (pesdb and efHUB 6 s, Transfermarkt 10 s) and caches through `scripts/cachedb.py`. The `pes.db` schema is in `common/db.py` and the repository paths in `common/paths.py`.

These interfaces are kept stable: the players and squad file formats (`common/playerfile.py`, `common/squadfile.py`), the `pes.db` schema, the cache files and their keys, `standard_pending` targets (keyed by `standard.targets.target_key`), and the candidate observer `(role, slot, stage)` prune relies on.

Notes:

- Ties: when equally rated best candidates compete for two open slots, the slot that comes first in the formation wins (`gameplan.lineup.fill_best_first`). Before December 2026 the order came from a Python set of slot indices (index 8 could come before 1); switching changed Austria's second and Japan's third squad.
- `fetch_number.py` starts Chromium only when a player's Transfermarkt id has to be searched for. A fully cached nation takes 0.42 s instead of 0.55 s.
- Without network requests, `fill_standard.py`'s time is almost all what-if drafts: one full draft of every squad per probed card (about 2.5 ms for a contender). Belgium probes about 5,600 cards; that took 19.9 s before the December 2026 speed-ups and takes 13.9 s now.
- A Transfermarkt profile page is one curl request and, only if that fails, one browser load (which first opens the home page to accept cookies). Before December 2026 the curl request was repeated straight away before the browser load.

## Tests

`python -m unittest discover -s tests -t .` runs the suite (Python 3.12 or later, standard library only). The tests build small synthetic rosters in in-memory SQLite. They never write `pes.db`, the nation files or `cache/`: the suite points `EFOOTBALL_CACHE_DIR` at a temporary folder.

- `test_drafting.py`: the draft rules. Starter stages, semi-proficient players never starting, wing substitutes and the `SS` fallback, unique players and numbers, recent and Epic numbers, a jersey failure opening a starter vacancy (and the extra wildcard), an open starter CB filled before its substitute CB, formation switches, squad counts and card exclusion between squads.
- `test_render.py`: the exact squad file, squads read back unchanged for every group, columns that stay aligned with accented names, and no worse slot for an unchanged roster.
- `test_repository_squads.py`: every ranked nation has a valid players file and a squad file, and redrafting every nation from a copy of `pes.db` gives the same squad files (that part is skipped when `pes.db` is missing).
- `test_files.py`: the players file format (tidy form, loose and old rows, line numbers of bad rows) and choosing nations and groups by name.
- `test_reserve.py`: who is called up from the reserve list: name order, a namesake refused, the national team as proof, a Highlight card dropped after a move, Standard replaced and special cards kept, pinned cards kept.
- `test_standard_search.py`: the Standard search with pesdb, efHUB, Transfermarkt and the pending store faked. Covers knock-on targets, more than eight rounds, a round whose only change is a replacement, targets never searched twice, an interrupted run resuming from pending, and the GK tiers.
- `test_recent_numbers.py`: a recent player's ESPN shirt number as jersey row 0, for rows added by the Standard search, called up from the reserve list and on a normal run; it replaces an older match's number and is left out when ESPN lists none.
- `test_espn_card_alias.py`: a `PLAYER_NAME_ALIASES` entry lets a latest-match player without a row find a card listed under the other name.
- `test_site_vacant.py`: the site data lists the empty starting places of every squad, not only the first, and old and new files give the same history rows.
- `test_site_clubs.py`: the club on the card wins, cards without a club and national-team cards use the current club, made-up names show the real club, and a retired player's national-team card uses the club at the date of its pack. The club lookup takes the current club and not the national team, asks only for new or old entries, and keeps the saved clubs when Transfermarkt does not answer.
- `test_match_wait.py`: when a matchday run waits for the next match: the first one to become due, none twice, none lost during a long refetch, and none more than a day away.
- `test_squad_changes.py`: the change summary reports changed players, ratings and numbers once each, and nothing for an unchanged squad.
- `test_moved_highlights.py`: which Highlight rows go: transfers, loans, returns from loan before and after the deadline, national-team cards by release date, a loan made permanent, reserve teams, players without a club. Also the deadline from FIFA's page, one pesdb search per player, and no row removed when a site does not answer.
- `test_prune.py`: prune keeps bench and wildcard cards, in reserve nations as in backup ones.
- `test_transfermarkt_requests.py`: one curl request, then at most one browser load, per profile page.
- `test_page_loading.py`: a Transfermarkt page whose load is aborted or still navigating is tried again (up to 3 times), and a shirt-number page that never loads skips that player instead of ending the run.
- `test_other_nationality.py`: cards of squad players listed under another nationality: found on other nations' lists and in name searches, accents and case ignored, left out when on the nation's own list, unavailable or not Standard, highest rated first.
- `test_squad_page_identity.py`: cards without a club matched on the national squad page (no height check, one-word and initial names, age differences, namesakes, partial names), cards with a club kept out of that rule, the same club and name outweighing the age, and the `DPMM FC` alias.

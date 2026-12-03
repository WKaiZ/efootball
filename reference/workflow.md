# efootball reference

Details moved out of the [README](../README.md): repo layout, file formats, the site pipeline, Standard auto-fill, card images, workflow flags, environment variables and scripts.

## Repo layout

```
nations/<group>/<country>/   per-nation inputs and drafted squads
  <country>_players.txt      player pool (hand-maintained)
  <country>.txt              drafted squad (generated)
nations/ranking.json         FIFA ranking snapshot used for grouping
scripts/                     command-line entry points and site build
jersey_fetch/                ESPN lineup + Transfermarkt jersey scraping
gameplan/                    draft builder (lineup, formation, jersey assignment)
common/                      country slug lookup
reference/                   draft rules (draft_gameplan_rules.txt) and this reference (workflow.md)
data/                        JSON kept out of pes.db (all committed):
  card_cache.json            card image ids per player row (also written by CI)
  img_cache.json             FotMob photo ids (written by CI)
  tm_img_cache.json          Transfermarkt photo URLs (written by CI)
  overrides.json             hand-edited Transfermarkt id overrides
  card_names.json            hand-edited players-file name -> pesdb name
  club_aliases.json          made-up eFootball club names -> real clubs (auto-learned, reviewed)
docs/                        static site: index.html, squads.json, players.json, history.json
pes.db                       SQLite: players, jersey history, game_data, plus the local caches (scripts/cachedb.py):
  pesdb_list, pesdb_list_card                pesdb Standard lists and name searches
  efhub_card                                 efHUB two-decimal ratings, positions, club, age, height by card id
  standard_tm                                Transfermarkt id/number results by card id ("id not found" is never cached)
  tm_club, tm_club_history                   Transfermarkt player's current club, profile and recent transfers
  tm_club_search, tm_squad, tm_squad_player  Transfermarkt club search results and squad pages
  club_alias_candidate                       votes for club aliases not yet saved to club_aliases.json
  standard_pending                           unfinished auto-fill searches, resumed on the next run
run_workflow.sh              local workflow wrapper
.github/workflows/           site.yml (build on push to main), tm-probe.yml (diagnostic)
```

Groups follow the FIFA men's ranking: `contenders` (1-20), `challengers` (21-50), `backup` (51-100), `reserve` (101+). Slugs follow FIFA labels (`cabo-verde`, `korea-republic`); scripts take a bare slug such as `france`.

## File formats

### `<country>_players.txt`

One row per player and main position. `#` lines and blank lines are ignored; a player may have several rows for different positions.

```
Name, MAIN_POS, RATING, RECENT, CARD_TYPE, [PROFICIENT_POSITIONS], [SEMIPROFICIENT_POSITIONS]
Pelé, CF, 99.81, False, Epic, [CF, SS], [AMF]
```

- `MAIN_POS`: `GK, CB, LB, RB, LWB, RWB, DMF, CMF, AMF, LMF, RMF, LWF, RWF, SS, CF`.
- `RECENT`: `True` if the player is in the latest national-team squad (rewritten from ESPN by the workflow).
- `CARD_TYPE`: `Epic`, `BigTime`, `Showtime`, `Highlight`, or `Standard`.

### `<country>.txt`

Drafted by `scripts/draft_gameplan.py`. Contenders get a First and Second Squad (later squads exclude cards already used); challengers get one squad; backup and reserve nations list starters only.

```
Starters:
  SLOT  PLAYER            POS  RATING  NO.
  CF    Adriano           CF    98.68  #9
  LWF   Ronaldinho        LWF   99.95  #10
  CB    VACANT
```

The formation starts from `CF, LWF, RWF, AMF, CMF, DMF, LB, CB, CB, RB, GK` and switches a slot (e.g. LWF to LMF, CF to SS) only for a higher-tier special card. Full selection and numbering rules are in [`reference/draft_gameplan_rules.txt`](./draft_gameplan_rules.txt).

## Site pipeline

`.github/workflows/site.yml` runs on every push to `main` (and on manual dispatch):

1. Runs `scripts/efootball_build.py`, which reads every nation's player and squad files plus `pes.db`, derives squad history from git, and writes `docs/squads.json`, `docs/players.json` and `docs/history.json`.
2. Resolves player photos (Transfermarkt, then FotMob) and card images, within a per-run request budget, caching results under `data/`.
3. Commits the updated JSON and caches back to `main`, which GitHub Pages serves.

Drafting squads and scraping jersey numbers happen locally with `run_workflow.sh`.

## Standard auto-fill

Special cards are added to `<country>_players.txt` by hand; the workflow never adds, removes or edits non-Standard rows. `run_workflow.sh` runs `scripts/fill_standard.py` after `fetch_game_data.py` and before `prune_unconsidered_standard.py`, so prune deletes any added row that can never be selected.

1. **Sync existing Standard rows.** Each row is linked to its pesdb card (cached id in `card_cache.json`, else a name match). The rating is set to efHUB's current two-decimal value, which always wins, and the proficient/semi-proficient lists are synced to efHUB's cached positions for the card (compared as sets, so order alone is not rewritten). If the cached card id is gone but the player has another Standard card at that position, the row is relinked to it. A row is removed only when the player has no Standard card at that position (checked with a cross-nationality name search) and its old card is listed as unavailable on pesdb; a card that can't be found at all is treated as a name mismatch and reported, never removed, as are unmatched or ambiguous names.
2. **Find slots that got worse.** The draft is simulated in memory and compared with the `<country>.txt` on disk, slot by slot (starters, substitutes, Second Squad, backup bench), using the drafter's own priority for each slot type. A slot got worse if its occupant ranks lower, ranks the same with a lower rating, or the slot went from filled to `VACANT`. Wildcards are compared in order by rating. Slots a Standard card could still improve are searched too, as upgrade targets: `VACANT` slots, slots held by a Standard card, substitute slots held by a non-Standard card playing a proficient/semi-proficient position or an `SS` on a wing, and wildcards. Starters and wildcards held by non-Standard cards are skipped, since Standard cards can't beat them (wildcards go by rating: special cards are rated 90+, and no Standard card reaches 86).
3. **Search.** For each worse slot, the nation's pesdb Standard cards (`availability=standard`) at the slot's position are walked from the highest OVR down; wildcard searches use all positions. Cards are read only as far as the walk gets: a position list the run already holds in full (the sync reads most of them) is used as it is; otherwise pesdb is asked for the list sorted by OVR (`sort=overall_rating`), one page at a time, and the pages already read are cached for the 24 hours and replayed before pesdb is asked for more (a partial list never counts as proof that a card is missing). The proficient and semi-proficient tiers ask pesdb only for the nation's other main positions that play the slot: for LWF, every `pos[]` but LWF with `lwf[min]=2`, or `lwf[min]=1` for semi-proficient, where efHUB's positions then drop the proficient ones. Cards already in the file are skipped. A higher-rated card of a player who already has a Standard row replaces that row only when the swap leaves no slot worse: a winger card can miss the squad where the player's midfield card held a bench spot. A card whose own position changed in an update always replaces its row. Before any Transfermarkt request, each candidate is pre-screened at OVR + 0.99 with a unique number, then at its exact efHUB rating. If even the best case isn't selected in the target's squad or an earlier one, the search stops, since lower cards can't do better. If the best case is selected for a different slot (for example an earlier squad's bench), the card is still checked at its exact rating and skipped if that misses the target too, and the walk goes on: a card that is too good for the target says nothing about the cards below it. A candidate also needs national-team numbers from Transfermarkt. The search stops at the first card that makes the squad there; other cards at that position with the same whole-number rating and numbers are added too, and tried cards with numbers are kept (prune decides). A tier stops as soon as a card's best case isn't selected at all (other slots get their own searches); a card that reaches the target in its best case but whose exact rating lands in a different slot is added as a bonus.
4. **Knock-ons.** After each added card, any slot it made worse becomes a new search target.

New rows are written as `Name, POS, RATING, RECENT, Standard, [proficient], [semi-proficient]` with the Transfermarkt name, `card_cache.json` is seeded with the card, and the file is sorted and reloaded into `pes.db`. If a site blocks or rate-limits the run, unfinished targets go to the `standard_pending` table in `pes.db` and resume next run.

Data sources:

- **pesdb.net**: the current Standard card list per nation and position (id, name, position, OVR).
- **efhub.com**: the two-decimal rating, computed with efHUB's own formula from the stats on the player page, plus proficient/semi-proficient positions. Refreshed when pesdb's OVR changes, after `EFOOTBALL_EFHUB_TTL_DAYS`, or when a cached entry has no positions yet.
- **Transfermarkt** only, for national numbers: the id comes from `MANUAL_ID_OVERRIDES`, otherwise from a `pes.db` player with the same name and Transfermarkt numbers for the nation, Transfermarkt's quick search, or a web search. Every id not from an override is accepted only if the Transfermarkt player's current club matches the card's club on efHUB; a mismatch moves on to the next candidate, and an unknown club on either side is not accepted. Existing `pes.db` jersey rows are reused only if they came from Transfermarkt (not ESPN seeds). "No numbers" is cached until `--rescrape`; "id not found yet" is never cached; an all-candidates club mismatch is retried after `EFOOTBALL_TM_REJECT_RETRY_DAYS`.
- **Identity check by club** in the sync: ambiguous or weak name matches are settled by comparing each card's efHUB club with the row player's Transfermarkt club, relinks need a club match, and a row with no cached card id and no Standard card is removed when an unavailable card with the same name and position (and a matching club, when known) is found.

Preview: `python scripts/fill_standard.py --dry-run <country>` prints every planned add, remove, rating update and search, with request counts per site. It leaves the players file, `card_cache.json` and `game_data` alone, but still fills the site caches, stores Transfermarkt lookups for candidates in `pes.db` (`prune_db.py` drops the ones no players file uses) and records unfinished targets in `standard_pending` (marked `dry_run`); the next run resumes them.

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
./run_workflow.sh                       # every nation with player rows
./run_workflow.sh france germany        # specific nations
./run_workflow.sh backup                # a whole group
./run_workflow.sh --lineup-only france  # refresh ESPN recent flags/numbers only
./run_workflow.sh --refetch france      # refresh lineup + reseed numbers; scrape new players
./run_workflow.sh --rescrape france     # full Transfermarkt re-scrape (slow)
python3 scripts/draft_gameplan.py france  # redraft from existing pes.db data
python3 scripts/efootball_build.py        # rebuild the site JSON
```

With `--refetch` or `--rescrape`, ESPN squad players who match no row in the players file are looked up on pesdb; if they have a Standard card, a row is added with `RECENT` `True` and the efHUB rating before the Transfermarkt loop runs (players without one are skipped and logged). `--rescrape` also clears that nation's cached Transfermarkt results in the `standard_tm` table, negatives included. `--lineup-only` adds nothing.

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
| `EFOOTBALL_TM_LIMIT` | `23` | Transfermarkt photos resolved per build run |
| `TRANSFERMARKT_INTERACTIVE` | unset | `1` opens a browser for Transfermarkt verification |
| `EFOOTBALL_PESDB_LIST_TTL_HOURS` | `24` | Hours a cached pesdb Standard list or name search is reused |
| `EFOOTBALL_PESDB_MIN_INTERVAL` | `6` | Seconds between pesdb list/search requests |
| `EFOOTBALL_PESDB_LIST_MAX_PAGES` | `60` | Max pages fetched for one pesdb nation list (per position) |
| `EFOOTBALL_EFHUB_TTL_DAYS` | `30` | Days before a cached efHUB rating is refreshed |
| `EFOOTBALL_EFHUB_MIN_INTERVAL` | `6` | Seconds between efHUB page loads |
| `EFOOTBALL_TM_MIN_INTERVAL` | `10` | Seconds between Transfermarkt requests in the Standard step (faster gets HTTP 403) |
| `EFOOTBALL_TM_CLUB_TTL_DAYS` | `30` | Days a cached Transfermarkt current club is reused |
| `EFOOTBALL_TM_REJECT_RETRY_DAYS` | `7` | Days before a card whose candidates all failed the club check is searched again |
| `SQUAD_SIM_DB` | `pes.db` | Database used by `scripts/squad_sim.py` when run directly |

## Scripts

- `scripts/efootball_build.py`: builds the site JSON, photos, card images, and squad history.
- `scripts/draft_gameplan.py`: drafts a nation's squad(s) into `<country>.txt`.
- `scripts/fetch_number.py`: ESPN lineup flags and Transfermarkt jersey history into `pes.db`.
- `scripts/fetch_game_data.py`: loads `<country>_players.txt` into `pes.db`.
- `scripts/prune_unconsidered_standard.py`: removes Standard rows that can never be selected.
- `scripts/fill_standard.py`: syncs Standard rows with pesdb/efHUB and adds Standard cards for slots that got worse.
- `scripts/efhub.py`: efHUB two-decimal rating and positions for a card id (`python scripts/efhub.py <card id>`).
- `scripts/standard_numbers.py`: Transfermarkt id and national numbers for pesdb Standard cards; `<country> --clear` drops the nation's cache.
- `scripts/squad_sim.py`: in-memory draft simulation and worse-slot check against `<country>.txt`.
- `scripts/cardfetch.py`: card lookup and matching against pesdb.net.
- `scripts/cachedb.py`: schema and read/write helpers for the cache tables in `pes.db`.
- `scripts/tmfetch.py`, `scripts/imgcache.py`: Transfermarkt photo fetching and cache.
- `scripts/sort_players.py`, `scripts/prune_db.py`, `scripts/merge_json_conflict.py`: maintenance (sort player files, drop orphaned DB rows, merge JSON conflicts).

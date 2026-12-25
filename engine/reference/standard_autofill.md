# Standard auto-fill

How `scripts/fill_standard.py` keeps the Standard cards in `players/<country>.csv`. The rest of the workflow is in [workflow.md](workflow.md).

Special cards are added by hand. Apart from [moved Highlight cards](workflow.md#highlight-cards-of-players-who-moved) and [reserve call-ups](workflow.md#reserve-list), the workflow never adds, removes or edits them. The step runs after `fetch_game_data.py` and before `prune_unconsidered_standard.py`, so prune deletes any added row that can never be a starter, substitute or wildcard.

Preview with `python engine/scripts/fill_standard.py --dry-run <country>`: it prints every planned add, removal, rating update and search, with request counts per site. It leaves the players file, `card_cache.json` and `game_data` alone, but still fills the site caches and records unfinished targets in `cache/standard_pending.jsonl` (marked `dry_run`), which the next run resumes.

## Data sources

- **pesdb.net**: the Standard cards per nation and position (id, name, position, OVR).
- **efhub.com**: the two-decimal rating, computed with efHUB's own formula from the stats on the player page, and the proficient and semi-proficient positions. Refreshed when pesdb's OVR or position changes, when the entry is older than the latest game update, or when it has no positions yet.
- **Transfermarkt**: national-team numbers, and who the player is ([below](#finding-the-transfermarkt-player)).

Cached pesdb lists and searches are used until the next game update (pesdb's Updates page names the version; checked at most once an hour) or the next Thursday 00:00 local time, whichever comes first. The Thursday rule (`gamever.weekly_cutoff`) exists because updates ship on Thursdays, and cards can disappear between the versions pesdb lists.

## Steps

### 1. Sync the existing Standard rows

Each row is linked to its pesdb card, then its rating is set to efHUB's current value and its position lists to efHUB's (compared as sets, so order alone is not rewritten). The card is looked for in this order:

1. The cached id in `card_cache.json`, on the list of the row's position and then on the nation's other lists.
2. The row's name on the nation's list, then the player's Transfermarkt names from the cached profile: display name, full name, and first given name with each later name ("Kaku" is pesdb's "Alejandro Romero").
3. A card at the position that an earlier run identified as the same Transfermarkt player.
4. A name search across all nationalities.
5. An unclaimed card at the position with the same two-decimal rating and position lists, whose efHUB build fits the Transfermarkt player (birth year, foot, height). Exactly one must qualify. This catches cards renamed in the game data.

A row whose cached card is gone is relinked to whatever card this finds.

Further rules:

- A row whose card is missing from its position list is checked after the other rows, when the lists of all the file's positions are in, so a card moved by an update (Sallai RMF → RB) is found without a name search.
- A cached card found at another position where a different row already holds it is a leftover duplicate link, not a move. The row looks for its own card.
- A row is removed only when the player has no Standard card at that position, checked with the cross-nationality search, and its old card is listed as unavailable on pesdb. A row with no cached id is removed when an unavailable card has the same name and position, and a matching club when known.
- A card that cannot be found at all counts as a name mismatch. It is reported, never removed, and so are unmatched or ambiguous names.
- Ambiguous or weak name matches are settled by comparing the card's efHUB club with the row player's Transfermarkt club. Relinks need a club match.

**Refused candidates.** The sync refuses a card and goes on to its next source, and finally to the removal check, when the identity check says no outright:

- the ages conflict;
- the clubs differ and the heights are more than `identity.HEIGHT_TOLERANCE` (7 cm) apart;
- one is a goalkeeper and the other an outfield player;
- the card has a made-up club already tied to a different real club, and its name is not exactly the row's name or its pesdb alias ("Alysson" at "Aston RB", a club tied to Aston Villa, is not Alisson of Shakhtar Donetsk).

A club mismatch with a fitting age and height is accepted, because card clubs lag behind transfers. Refused candidates do not block a removal; they are reported with it.

### 2. Find the slots to search

The draft is simulated in memory and compared with `squads/<country>.txt`, slot by slot, with the drafter's own priorities. Wildcards are compared in order of rating. Two kinds of target are searched:

- **Worse slots**: the occupant ranks lower, ranks the same with a lower rating, or the slot became `VACANT`.
- **Upgrade targets**, which a Standard card could still improve: `VACANT` slots, slots held by a Standard card, wildcards, and substitute slots where a non-Standard card plays a proficient or semi-proficient position or an `SS` plays on a wing.

Starters and wildcards held by non-Standard cards are skipped: special cards are rated 90 or more, and no Standard card reaches 86.

### 3. Search each target

The nation's available Standard cards at the slot's position are walked from the highest OVR down, tier by tier: main position (plus `SS` for a substitute wing), proficient, and for substitutes semi-proficient. Wildcard searches use all positions. Tiers below the current occupant and cards already in the file are skipped.

**Requests.** A position list the run already holds in full is used as it is. Otherwise pesdb is asked for the list sorted by OVR, one page at a time, only as far as the walk gets. Pages already read are replayed first, and a partial list never proves that a card is missing. The lower tiers ask only for other main positions that play the slot: for LWF, every position but LWF with `lwf[min]=2` (proficient) or `lwf[min]=1` (semi-proficient). GK targets skip those tiers as long as no known outfield card lists GK.

**Pre-screen.** Before any Transfermarkt request, a candidate is drafted at OVR + 0.99 with a unique number, then at its exact efHUB rating:

- Best case not selected in an earlier squad, nor as a starter or substitute in the target's squad (as a wildcard when the target is one): the tier stops, since lower cards cannot do better, and the next tier starts.
- Best case selected for a different slot: the card is checked at its exact rating and skipped if that misses the target too. The walk goes on.
- Best case reaches the target, but the exact rating lands in another slot: the card is added as a bonus.

**Adding.** A candidate also needs national-team numbers from Transfermarkt. The search stops at the first card that makes the target slot itself. A card that lands in another section is kept and the walk goes on. Other cards at the target's positions with the same whole-number rating and numbers are added too, and prune decides.

**One player, two cards.** A higher-rated card of a player who already has a Standard row at the same position (at any position in nations with a single squad) replaces that row only if no slot gets worse. A card whose own position changed in an update always replaces its row.

**Position.** A card's position is the first of its efHUB positions, even when the pesdb list differs: lists fetched on an update's release day can still show the old one.

### 4. Knock-ons and rounds

After each added card, any slot it made worse becomes a new target, even if that slot already had an upgrade search. When the queue is empty and the round changed any row, the targets are computed again from the updated draft, because a late addition can free a number or a bench slot that an earlier target gave up on. Rounds repeat until one changes nothing or finds no new target. Each card is added or relinked once, and slots whose occupant did not change are not searched again.

### 5. Squad players with a card of another nationality

A player who switched national teams often keeps the old nationality in the game: Czechia's Ryan Naderi has a Germany Standard card. Every player of the latest ESPN squad without a row is looked up by full name (two or more words) among the Standard cards in every cached pesdb list and search, with no extra request (`cardfetch.cards_named`). So a card is only found once some cached list or search has seen it.

- Cards on the nation's own list are left to the normal walk. Cards last seen on an unavailable list are dropped.
- The others go through the same pre-screen, efHUB rating and Transfermarkt check, so the player must match the card (club, age, height) and have senior numbers for this nation.
- The [rule for cards without a club](#cards-without-a-club) does not apply: such a card belongs to the other nation's team.
- A nation with no Standard cards of its own still runs this step.

### Writing

New rows get the Transfermarkt name. `recent` is copied from the player's other rows, or else matched against the latest ESPN squad as in [Recent flags](workflow.md#recent-flags); the simulated draft uses the same flag and shirt number. The card is added to `card_cache.json`, and the file is sorted and loaded into `pes.db`. If a site blocks the run, unfinished targets go to `cache/standard_pending.jsonl` and the next run resumes them.

## Licence-free (data-only) cards

The game data holds a second card under a made-up name for players Konami has no licence for ("Damon Smyth" is Martin Boyle). The game never offers these cards. efHUB shows them with no club, a GP price of 0 and level cap 1 (`efhub.data_only`). Real cards may lack one or two of the three, never all.

- The search skips such a card as soon as its efHUB entry is read, and never adds or relinks one.
- The sync removes a row linked to one. It also removes a row whose card is gone when nothing carries the row's name and an unclaimed data-only card at its position is an exact copy of the row, or has the efHUB fingerprint of another card of the player (Adam Taggart's card became "Byron Chilton").

## Finding the Transfermarkt player

`scripts/standard_numbers.py` and `scripts/identity.py` try these sources in order:

1. `MANUAL_ID_OVERRIDES` ([below](#overrides)).
2. For a [card without a club](#cards-without-a-club), the nation's squad pages.
3. A `pes.db` player with the same name and Transfermarkt numbers for the nation. Numbers seeded from ESPN do not count.
4. A name on the nation's squad pages.
5. The [fingerprint](#fingerprints) of a card whose player is known.
6. Transfermarkt's quick search with the full names, then the attributes on the squad pages, then the quick search with single names.
7. A web search.
8. ESPN's player search, for other spellings to try in the quick search.
9. The squad pages of the card's club.

Within a run every card and player is looked up once. "No numbers" is cached until `--rescrape`, and a player with no senior call-up in Transfermarkt's career data gets it without loading the numbers page. A card nobody identified is searched again after `EFOOTBALL_TM_NOTFOUND_RETRY_DAYS`, one whose candidates all failed the club check after `EFOOTBALL_TM_REJECT_RETRY_DAYS`, and one interrupted by a site failure on the next run.

### Checks on every match

- **Position and age.** A goalkeeper is never an outfield player, and the ages must agree within a year.
- **Club.** The card's efHUB club is compared with the player's current Transfermarkt club. When they match, the player is accepted and the height is not compared. efHUB's "Event Team" clubs count as unknown and are never learned as an alias.
- **No club match** (loans, made-up or renamed clubs). A full name match with the same age is accepted only when the heights are within `identity.HEIGHT_TOLERANCE` (7 cm); otherwise Genoa's "Vítinha" becomes PSG's Vitinha, also 26. A weak name match is refused.
- **Names.** Two two-word names with the same surname match only when the first names are alike: the same word, an initial, a short form, a small typo or the same sound. A shared initial is not enough ("Douglas Luiz" is not "David Luiz"). A one-word row such as "Gabriel" matches a longer card name only when the player's full Transfermarkt name agrees.

### National squad pages

One page per nation for each of the last three seasons lists every call-up with birth date, height, foot and position. A name match needs the club to match and the position and height not to contradict the card. When the club cannot confirm (none, made-up or spelled differently), the age must agree, the height must be within 3 cm and the position must fit. Cached matches without club evidence are checked again on the next run.

If a full-name quick search finds nobody, the card is matched by attributes instead. efHUB's fetch year minus the age gives the birth year, which must match exactly, as must the foot; a position must fit and the height must be within 7 cm. Exactly one player must qualify, share part of the card's name and play for the card's club, and the player's other cards must have the same fingerprint. Without the club check this picks the wrong call-up in big squads ("Li Ke" is Nico Yennaris, not Qiuming Wang).

### Cards without a club

A card with no club on efHUB is a national-team card, and nearly all of them belong to players with numbers for the nation. They are looked up on the squad pages first, without comparing clubs or heights (`identity.national_card_player`):

1. The name and the age (within a year) agree. For one-word names and initials the position must fit too. Namesakes are separated by identical name, birth year and position, in that order.
2. Otherwise, the only player with the identical full name, even if the age differs.
3. Otherwise, the only player who shares a name word of at least four letters, the birth year and a fitting position ("Gatito Fernández" is Roberto Fernández). Doubled letters and split words count as the same word.

These rules are not used for cards with a club, where the third would be wrong in about 5% of cases.

### Quick search

- A hit that shares only the surname and first initial with the card needs a club match.
- A hit from a one-word search that shares only a given name with a two-word card name, and lacks every later word of it, is refused even at the same club: "Vitor Figueiredo" of Palmeiras is not Vitor Roque of Palmeiras. Searches of several words are exempt, since Transfermarkt matched every word.
- A hit with the same full name at the same club is accepted even if the age differs, when the heights are within 7 cm and no other hit fits better.
- If the full-name search fails for technical reasons, the lookup stops and is retried on the next run instead of trying the surname alone.

### Club squad pages

The card's club is looked up with Transfermarkt's club search, preferring a club in the card's nation, then by the club's core word ("Shorta" for "Al Shorta SC"). Names that differ completely go in `club_aliases.json` ("Air Force Club" is Al-Quwa Al-Jawiya). On the first-team and youth pages, the age must agree within a year and a name word must agree, as written or by its consonants ("Rashid Mjeran" is "Rashid Mejairan").

If no name agrees, the only player with the card's birth year and main position and a height within 3 cm is taken, and only if the name is a single nickname ("Neneco" for "Carlos Rentería") or shares a part with the card's.

The current club of a player already in the file comes from the cached profile, then from squad pages fetched within `EFOOTBALL_TM_CLUB_TTL_DAYS`, then from the profile page.

### Fingerprints

Two cards with the same efHUB birth year, height, foot and weak foot and a weight within 2 kg have the same fingerprint. A card with the fingerprint of a known player's card, and a position in common, is that player, unless:

- the clubs clash: two different real clubs, or two made-up ones with different place names. A made-up club against a real one, or a missing club, decides nothing;
- several known players share the fingerprint;
- both cards are selectable and their names share no word, as written or by consonants. Konami gives many young players the same placeholder build (170 cm, 70 kg).

A cached identity that breaks these rules is dropped and the card is identified again.

### Overrides

When the evidence supports a player but no rule can confirm it (a wrong age in the game data, a placeholder birth date, a loan), or a row is linked to the wrong player, add the player's id to `MANUAL_ID_OVERRIDES` in `jersey_fetch/constants.py`, keyed by the card's pesdb name. `fetch_game_data.py` reads the same table, so it also decides which player a row resolves to. `data/overrides.json` is a different table: the site build reads it, and `scripts/reserve.py` reads its `_reserve` key.

- For a player with no Transfermarkt page, use `"player_id": None` with an `espn_id`. The card then counts as identified, without numbers.
- An override applies to every card of the nation with that name, or only to one position if keyed by position. It is not used for a card that is plainly someone else: a club clash with an age conflict or a height gap, or, when no club confirms it, an age gap of more than 10 years (`OVERRIDE_AGE_GAP`). Brazil's `denilson` override, a retired winger of 49, must not catch a 25-year-old Denilson.
- A new override replaces the cached verdict on the next run.

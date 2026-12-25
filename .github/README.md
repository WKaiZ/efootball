# efootball

This repo picks a national-team squad for every country in eFootball (Konami's football video game) from a hand-kept player pool, adds real jersey numbers, and publishes the squads as the site The Call-Up at https://wkaiz.github.io/efootball/.

## Quick start

```bash
conda create -n pes python=3.12 -y && conda activate pes
pip install -r engine/requirements.txt && python -m playwright install chromium
./run_workflow.sh <country>                   # scrape, fill and draft one nation, e.g. france (minutes; uses the network)
python3 engine/scripts/draft_gameplan.py <country> # redraft from the data already in pes.db (offline)
python3 -m http.server -d docs 8000                # preview the site at http://localhost:8000
```

`run_workflow.sh` activates the `pes` env itself. It also takes a group name (`backup`) or no argument (every nation), plus `--refetch`, `--rescrape` and `--lineup-only`; see the [reference](../engine/reference/workflow.md#running-locally).

## Layout

| Path | What it is |
|---|---|
| [`players/`](../players) | each nation's player pool, edited by hand |
| [`squads/`](../squads) | each nation's drafted squads, generated |
| [`docs/`](../docs) | the site; GitHub Pages only serves it from here |
| [`run_workflow.sh`](../run_workflow.sh) | local workflow entry point |
| [`engine/`](../engine) | scripts, `pes.db`, caches, tests and reference |

## Maintaining the squads

Add special cards to `players/<country>.csv`, or to `players/_reserve.csv` if the player has yet to receive a national-team call-up. The workflow maintains Standard rows, moves reserve cards into national pools after call-ups, and removes eligible Highlight cards when players change clubs.

Pull before running the local workflow, then commit its results to `main`. Local and scheduled runs both update `engine/pes.db`, which Git cannot merge.

- [Workflow reference](../engine/reference/workflow.md) for automation, file formats, configuration, and card-art review.
- [Standard auto-fill](../engine/reference/standard_autofill.md) for card search, identity matching, and overrides.
- [Draft rules](../engine/reference/draft_gameplan_rules.txt) for selection and shirt numbers.

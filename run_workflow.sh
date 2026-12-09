#!/usr/bin/env bash

set -euo pipefail

ENV_NAME="${ENV_NAME:-pes}"
export PYTHONUNBUFFERED=1
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  echo "Usage: ./run_workflow.sh [--refetch | --rescrape | --lineup-only] [--game-index <N>] [<country> | <group> ...]"
  echo
  echo "Examples:"
  echo "  ./run_workflow.sh"
  echo "  ./run_workflow.sh --refetch"
  echo "  ./run_workflow.sh --lineup-only france"
  echo "  ./run_workflow.sh france"
  echo "  ./run_workflow.sh --refetch france       # refresh lineup + fetch only uncached players"
  echo "  ./run_workflow.sh --rescrape france      # force a Transfermarkt re-scrape of every player"
  echo "  ./run_workflow.sh --refetch --game-index 2 morocco"
  echo "  ./run_workflow.sh belgium france germany"
  echo "  ./run_workflow.sh backup"
  echo "  ./run_workflow.sh --lineup-only challengers"
}

REFETCH_FLAG=""
RESCRAPE_FLAG=""
LINEUP_ONLY_FLAG=""
GAME_INDEX_VALUE=""
countries=()
groups=()
selection_given=0
args=("$@")
i=0
while [ $i -lt ${#args[@]} ]; do
  arg="${args[$i]}"
  if [ "$arg" = "--help" ] || [ "$arg" = "-h" ]; then
    usage
    exit 0
  elif [ "$arg" = "--refetch" ] || [ "$arg" = "--refresh" ] || [ "$arg" = "--no-cache" ]; then
    REFETCH_FLAG="--refetch"
  elif [ "$arg" = "--rescrape" ]; then
    RESCRAPE_FLAG="--rescrape"
  elif [ "$arg" = "--lineup-only" ] || [ "$arg" = "--espn-lineup" ]; then
    LINEUP_ONLY_FLAG="--lineup-only"
  elif [ "$arg" = "--game-index" ]; then
    i=$((i + 1))
    if [ $i -ge ${#args[@]} ]; then
      echo "Error: --game-index requires a value." >&2; exit 1
    fi
    game_index="${args[$i]}"
    if [[ ! "$game_index" =~ ^[1-9][0-9]*$ ]]; then
      echo "Error: --game-index must be a positive integer." >&2; exit 1
    fi
    GAME_INDEX_VALUE="$game_index"
  else
    selection_given=1
    case "$arg" in
      contender|contenders) groups+=("contenders") ;;
      challenger|challengers) groups+=("challengers") ;;
      backup) groups+=("backup") ;;
      reserve) groups+=("reserve") ;;
      *) countries+=("$arg") ;;
    esac
  fi
  i=$((i + 1))
done

if { [ -n "$REFETCH_FLAG" ] || [ -n "$RESCRAPE_FLAG" ]; } && [ -n "$LINEUP_ONLY_FLAG" ]; then
  echo "Error: use either --refetch/--rescrape or --lineup-only, not both." >&2
  exit 1
fi
if [ -n "$REFETCH_FLAG" ] && [ -n "$RESCRAPE_FLAG" ]; then
  echo "Error: use either --refetch or --rescrape, not both." >&2
  exit 1
fi

fetch_args=()
[ -n "$REFETCH_FLAG" ] && fetch_args+=("$REFETCH_FLAG")
[ -n "$RESCRAPE_FLAG" ] && fetch_args+=("$RESCRAPE_FLAG")
[ -n "$LINEUP_ONLY_FLAG" ] && fetch_args+=("$LINEUP_ONLY_FLAG")
[ -n "$GAME_INDEX_VALUE" ] && fetch_args+=(--game-index "$GAME_INDEX_VALUE")

for group in "${groups[@]:-}"; do
  for players_file in "$ROOT_DIR"/nations/"$group"/*/*_players.txt; do
    if [ ! -f "$players_file" ] || ! grep -Eq '^[[:space:]]*[^#[:space:]].*,' "$players_file"; then
      continue
    fi
    country="$(basename "$(dirname "$players_file")")"
    duplicate=0
    for existing in "${countries[@]:-}"; do
      if [ "$existing" = "$country" ]; then
        duplicate=1
        break
      fi
    done
    if [ "$duplicate" -eq 0 ]; then
      countries+=("$country")
    fi
  done
done

if [ "${#countries[@]}" -eq 0 ] && [ "$selection_given" -eq 0 ]; then
  seen=()
  for players_file in "$ROOT_DIR"/nations/*/*/*_players.txt; do
    if [ ! -f "$players_file" ]; then
      continue
    fi
    if ! grep -Eq '^[[:space:]]*[^#[:space:]].*,' "$players_file"; then
      continue
    fi
    country="$(basename "$(dirname "$players_file")")"
    duplicate=0
    for existing in "${seen[@]:-}"; do
      if [ "$existing" = "$country" ]; then
        duplicate=1
        break
      fi
    done
    if [ "$duplicate" -eq 0 ]; then
      seen+=("$country")
      countries+=("$country")
    fi
  done
  if [ "${#countries[@]}" -eq 0 ]; then
    echo "Error: no country folders with *_players.txt were found." >&2
    exit 1
  fi
fi

if [ "${#countries[@]}" -eq 0 ]; then
  echo "Error: no nations with populated *_players.txt files matched the selection." >&2
  exit 1
fi

if ! command -v conda >/dev/null 2>&1; then
  echo "Error: conda is not available in PATH." >&2
  exit 1
fi

source "$(conda info --base)/etc/profile.d/conda.sh"
conda activate "$ENV_NAME"

cd "$ROOT_DIR"

export EFOOTBALL_WORKFLOW_LOCK_HELD=1

not_converged=()

run_country() {
  local country="$1"
  exec 8>>"$ROOT_DIR/.workflow.active"
  python common/runlock.py shared 8
  python scripts/fetch_number.py ${fetch_args[@]+"${fetch_args[@]}"} "$country"
  python scripts/fetch_game_data.py "$country"
  if [ -z "$LINEUP_ONLY_FLAG" ]; then
    if [ -n "$RESCRAPE_FLAG" ]; then
      python scripts/standard_numbers.py "$country" --clear
    fi
    local rc=0
    python scripts/fill_standard.py "$country" || rc=$?
    if [ "$rc" -eq 3 ]; then
      not_converged+=("$country")
    elif [ "$rc" -ne 0 ]; then
      exit "$rc"
    fi
    python scripts/prune_unconsidered_standard.py "$country"
    python scripts/draft_gameplan.py "$country"
  fi
  exec 8>&-
  if [ -z "$LINEUP_ONLY_FLAG" ]; then
    python common/runlock.py prune
  fi
}

for country in "${countries[@]}"; do
  group="$(find "$ROOT_DIR/nations" -mindepth 2 -maxdepth 2 -type d -name "$country" 2>/dev/null | head -n 1 | xargs -n 1 dirname | xargs -n 1 basename)" || group=""
  echo
  printf '%s · %s\n' "$country" "${group:-unknown}"
  printf '%s\n' "$(printf '─%.0s' $(seq 1 56))"
  run_country "$country"
done

if [ "${#not_converged[@]}" -gt 0 ]; then
  echo >&2
  echo "ERROR: the Standard search did not converge within its round limit for: ${not_converged[*]}" >&2
  echo "       Rows were written and squads redrafted, but rerun these nations to settle them." >&2
  exit 3
fi

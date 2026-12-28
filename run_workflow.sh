#!/usr/bin/env bash

set -euo pipefail

ENV_NAME="${ENV_NAME:-pes}"
export PYTHONUNBUFFERED=1
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_DIR="$ROOT_DIR/engine"
SQUADS_DIR="$ROOT_DIR/squads"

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
  echo "  ./run_workflow.sh --lineup-only challenger"
  echo
  echo "Drafting runs also refresh the manager recommendations of the nations they ran."
}

REFETCH_FLAG=""
RESCRAPE_FLAG=""
LINEUP_ONLY_FLAG=""
GAME_INDEX_VALUE=""
selection=()
args=("$@")
i=0
while [ $i -lt ${#args[@]} ]; do
  arg="${args[$i]}"
  if [ "$arg" = "--help" ] || [ "$arg" = "-h" ]; then
    usage
    exit 0
  elif [ "$arg" = "--refetch" ]; then
    REFETCH_FLAG="--refetch"
  elif [ "$arg" = "--rescrape" ]; then
    RESCRAPE_FLAG="--rescrape"
  elif [ "$arg" = "--lineup-only" ]; then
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
    selection+=("$arg")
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

if ! command -v conda >/dev/null 2>&1; then
  echo "Error: conda is not available in PATH." >&2
  exit 1
fi

source "$(conda info --base)/etc/profile.d/conda.sh"
conda activate "$ENV_NAME"

cd "$ENGINE_DIR"

selected="$(python common/nations.py ${selection[@]+"${selection[@]}"})"
if [ -z "$selected" ]; then
  echo "Error: no players files matched the selection." >&2
  exit 1
fi

export EFOOTBALL_WORKFLOW_LOCK_HELD=1
LOG_DIR="$ENGINE_DIR/logs"
mkdir -p "$LOG_DIR"
find "$LOG_DIR" -type f \( -name 'workflow-*.log' -o -name 'workflow.log' \) -mmin +4320 -delete
WORKFLOW_LOG="$LOG_DIR/workflow-$(date '+%Y%m%d-%H%M%S')-$$.log"
printf 'Workflow started %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" >> "$WORKFLOW_LOG"

UPDATE_TACTICS=1
squads_only=()
if [ -n "$LINEUP_ONLY_FLAG" ] || [ "${EFOOTBALL_SKIP_SITE_BUILD:-0}" = "1" ]; then
  UPDATE_TACTICS=0
  squads_only=(--squads-only)
fi

run_country() {
  local country="$1"
  exec 8>>"$ENGINE_DIR/.workflow.active"
  python common/runlock.py shared 8
  if [ -z "$LINEUP_ONLY_FLAG" ]; then
    python scripts/prune_moved_highlights.py "$country"
  fi
  python scripts/fetch_number.py ${fetch_args[@]+"${fetch_args[@]}"} "$country"
  python scripts/fetch_game_data.py "$country"
  if [ -z "$LINEUP_ONLY_FLAG" ]; then
    if [ -n "$RESCRAPE_FLAG" ]; then
      python scripts/standard_numbers.py "$country" --clear
    fi
    python scripts/fill_standard.py "$country"
    python scripts/prune_unconsidered_standard.py "$country"
    python scripts/draft_gameplan.py "$country"
    python scripts/refresh_national_caps.py "$country"
    if [ "$UPDATE_TACTICS" -eq 1 ]; then
      python scripts/efootball_build.py --nations "$country"
      python scripts/squad_managers.py --starter-details 85 "$country"
    fi
  fi
  exec 8>&-
  if [ -z "$LINEUP_ONLY_FLAG" ]; then
    python common/runlock.py prune
  fi
}

exec 4>&2
old_squad=""
running=""
finish() {
  local code=$?
  rm -f "$old_squad" "${EFOOTBALL_WORKFLOW_REPORT:-}"
  if [ "$code" -ne 0 ] && [ -n "$running" ]; then
    printf '%s stopped before it was finished. End of %s:\n' "$running" "$WORKFLOW_LOG" >&4
    tail -n 6 "$WORKFLOW_LOG" | sed 's/^/  /' >&4
  fi
}
trap finish EXIT

if [ "$UPDATE_TACTICS" -eq 1 ]; then
  running="Manager list"
  python scripts/squad_managers.py --refresh 85 --catalog-only >> "$WORKFLOW_LOG" 2>&1
  running=""
fi

first_country=1
while read -r country group <&3; do
  old_squad="$(mktemp)"
  EFOOTBALL_WORKFLOW_REPORT="$(mktemp)"
  export EFOOTBALL_WORKFLOW_REPORT
  squad_path="$SQUADS_DIR/$country.txt"
  if [ -f "$squad_path" ]; then
    cp "$squad_path" "$old_squad"
  fi
  printf '\n%s · %s\n' "$country" "$group" >> "$WORKFLOW_LOG"
  running="$country"
  run_country "$country" 3<&- >> "$WORKFLOW_LOG" 2>&1
  running=""
  if [ "$first_country" -eq 0 ]; then
    printf '\n'
  fi
  printf '%s · %s\n' "$country" "$group"
  first_country=0
  cat "$EFOOTBALL_WORKFLOW_REPORT"
  python scripts/print_squad_changes.py "$old_squad" "$squad_path" ${squads_only[@]+"${squads_only[@]}"}
  rm -f "$old_squad" "$EFOOTBALL_WORKFLOW_REPORT"
done 3<<< "$selected"

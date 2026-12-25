_efootball_completion_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

_efootball_run_workflow_complete() {
  local current players_file
  local -a candidates
  current="${COMP_WORDS[COMP_CWORD]}"
  candidates=(--refetch --rescrape --lineup-only --game-index contender challenger backup reserve)
  for players_file in "$_efootball_completion_root"/players/[a-z]*.csv; do
    candidates+=("$(basename "$players_file" .csv)")
  done
  COMPREPLY=($(compgen -W "${candidates[*]}" -- "$current"))
}

complete -F _efootball_run_workflow_complete ./run_workflow.sh run_workflow.sh

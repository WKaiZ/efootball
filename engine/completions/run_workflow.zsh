_efootball_completion_root=${${(%):-%N}:A:h:h:h}

_efootball_run_workflow() {
  local -a nations
  nations=("$_efootball_completion_root"/players/[a-z]*.csv(N:t:r))
  compadd -- --refetch --rescrape --lineup-only --game-index contender challenger backup reserve "${nations[@]}"
}

compdef _efootball_run_workflow ./run_workflow.sh run_workflow.sh

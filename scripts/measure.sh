#!/bin/zsh
# Measured search + eval run, for comparing pipeline changes.
#
# usage: scripts/measure.sh <claim> <tag> <eval label> [search args...]
#   e.g. caffeinate -i scripts/measure.sh N13 r4_prefilter "R4 keyword pre-filter"
#
# Runs `search <claim> --fresh` (or `--resume`, if given, to finish an interrupted run),
# samples the Ollama runner's peak RSS every 2 s, then runs `eval search <claim>`.
# Logs go to evals/runs/<tag>.{log,time,mem} (git-ignored); a resume appends to the log
# and writes <tag>.resume.{time,mem}.
set -u
REPO=${0:A:h:h}; CLAIM=$1; TAG=$2; LABEL=$3; shift 3
cd $REPO
RUNS=$REPO/evals/runs; mkdir -p $RUNS

if [[ ${1:-} == --resume ]]; then
  mode=(--resume); suffix=.resume
else
  mode=(--fresh "$@"); suffix=
fi
LOG=$RUNS/$TAG.log; TIME=$RUNS/$TAG$suffix.time; MEM=$RUNS/$TAG$suffix.mem

# Unload the model first: llama-server's prompt cache grows across runs (up to ~8 GB) and
# makes later runs swap, so each run starts on a fresh runner.
read model ollama_url < <(uv run python -c "from liftlab import config; print(config.LLM_MODEL, config.OLLAMA_URL)")
curl -s $ollama_url/api/generate -d "{\"model\":\"$model\",\"keep_alive\":0}" >/dev/null; sleep 3

if [[ -n $suffix ]]; then
  /usr/bin/time -l uv run python -u -m liftlab search $CLAIM $mode >> $LOG 2> $TIME &
else
  /usr/bin/time -l uv run python -u -m liftlab search $CLAIM $mode > $LOG 2> $TIME &
fi
RUN=$!
peak=0
while kill -0 $RUN 2>/dev/null; do
  for pid in $(pgrep -f llama-server); do
    rss=$(ps -o rss= -p $pid 2>/dev/null | tr -d ' '); [[ -n $rss && $rss -gt $peak ]] && peak=$rss
  done
  sleep 2
done
wait $RUN; code=$?
echo "search exit $code; peak ollama runner RSS: $((peak / 1024)) MB" | tee $MEM
grep "maximum resident" $TIME | awk '{printf "peak search process RSS: %d MB\n", $1/1048576}' | tee -a $MEM
grep -E "Done in|^  ! " $LOG | tail -5
[[ $code -eq 0 ]] && uv run python -m liftlab eval search $CLAIM --label "$LABEL"

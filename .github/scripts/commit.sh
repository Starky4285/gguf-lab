#!/usr/bin/env bash
# Commit what the engine wrote and push it. If the app pushed an order in the meantime, rebase and retry.
set -uo pipefail
mode="${1:-run}"
git config user.name "paper-trader-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A docs/data orders
if git diff --cached --quiet; then
  echo "Nothing new to save."
  exit 0
fi
git commit -q -m "data: $mode $(TZ=Asia/Kolkata date '+%d %b %H:%M') IST"
for i in 1 2 3 4 5 6; do
  if git push -q origin HEAD:paper-trader; then
    echo "Saved."
    exit 0
  fi
  echo "Push rejected (attempt $i): rebasing on the latest branch."
  sleep $((i * 2))
  git pull -q --rebase -X theirs origin paper-trader || git rebase --abort
done
echo "Could not push after 6 attempts."
exit 1

#!/bin/sh
# The first index builds, once after the first apply: starts the one-off build jobs side by side
# and waits for them (EU laws about three minutes, laws about 15, council 10 to 20 minutes, votes
# about an hour). The servers pick the new files up from the bucket within GOVBOT_STORE_EVERY
# minutes. The council build reads about 1.3 GB from Open Raadsinformatie: run it only with the
# maintainer's go.
# Needs tofu, with the same state access as the apply, and scw with the deploy key:
#   SCW_ACCESS_KEY=... SCW_SECRET_KEY=... AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
#     deploy/scaleway/first-run.sh
set -eu
here=$(dirname "$0")
region=$(tofu -chdir="$here" output -raw region)
jobs=$(tofu -chdir="$here" output -raw index_jobs)  # "name=id name=id ..."
logs=$(mktemp -d)

for job in $jobs; do
  name=${job%%=*}
  echo "started $name"
  scw jobs definition start "${job#*=}" region="$region" --wait -o json > "$logs/$name.json" &
done
wait

failed=0
for job in $jobs; do
  name=${job%%=*}
  if grep -q '"state": *"succeeded"' "$logs/$name.json"; then
    echo "$name: succeeded"
  else
    echo "$name: failed, see $logs/$name.json and the job's logs in Cockpit"
    failed=1
  fi
done
exit "$failed"

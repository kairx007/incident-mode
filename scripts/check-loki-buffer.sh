#!/usr/bin/env bash
# Push the same pair to both stores and check their query windows.
set -euo pipefail

main="http://$(docker compose port loki 3100)/loki/api/v1"
buffer="http://$(docker compose port loki-buffer 3100)/loki/api/v1"
now=$(date +%s)
run="retention-$now-$RANDOM"
old="$((now - 35 * 60))000000000"
recent="$((now - 5 * 60))000000000"
payload=$(jq -nc --arg run "$run" --arg old "$old" --arg recent "$recent" '{
  streams: [
    {stream:{service_name:"retention-check",age:"old"},values:[[$old, $run]]},
    {stream:{service_name:"retention-check",age:"recent"},values:[[$recent, $run]]}
  ]
}')

check() {
  local api=$1 expected=$2
  curl --fail --silent --show-error -H 'Content-Type: application/json' \
    --data-binary "$payload" "$api/push"
  curl --fail --silent --show-error --get "$api/query_range" \
    --data-urlencode "query={service_name=\"retention-check\"} |= \"$run\"" \
    --data-urlencode "start=$((now - 3600))000000000" \
    --data-urlencode "end=${now}000000000" |
    jq -e --argjson expected "$expected" \
      '.status == "success" and ([.data.result[].stream.age] | sort) == $expected' >/dev/null
}

check "$main" '["old","recent"]'
check "$buffer" '["recent"]'
echo "Main returned the 35m and 5m samples. Buffer returned only the 5m sample."

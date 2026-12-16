#!/usr/bin/env bash
# Chat with the booking assistant as a client (run scripts/local_up.sh and local_demo.sh first).
# Type a quick reply's number, or free text (free text needs a chat model, see local_demo.sh).
# /quit closes the session.
#
#   scripts/local_chat.sh [phone] [language]     # defaults: +40700000001 en
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
[[ -f "$ROOT/.local/env.sh" ]] || { echo "run scripts/local_up.sh first" >&2; exit 1; }
# shellcheck source=/dev/null
. "$ROOT/.local/env.sh"
PHONE=${1:-+40700000001}
LANGUAGE=${2:-en}

post() { # path json
  curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
    "$API$1" -d "$2"
}

show() { # prints a SessionTurn; sets SESSION_STATUS and REPLY_IDS
  local turn=$1
  if jq -e '.code' <<<"$turn" >/dev/null 2>&1; then
    printf '\033[1;31m%s\033[0m\n' "$(jq -r '"\(.status) \(.code): \(.detail // .title)"' <<<"$turn")"
    SESSION_STATUS=error; REPLY_IDS=(); return
  fi
  jq -r '.messages[] | "assistant: \(.text)"' <<<"$turn"
  local i=1 label group shown=
  REPLY_IDS=()
  while IFS=$'\t' read -r id label group; do
    [[ -z $id ]] && continue
    # Slots carry their resource as `group`: named once above its times.
    [[ $group != "$shown" ]] && { [[ -n $group ]] && printf '  %s\n' "$group"; shown=$group; }
    printf '  [%d] %s\n' "$i" "$label"
    REPLY_IDS+=("$id"); i=$((i + 1))
  done < <(jq -r '.quick_replies[] | "\(.id)\t\(.label)\t\(.group // "")"' <<<"$turn")
  jq -r 'select(.appointment) | .appointment | "  appointment \(.reference_code): \(.status) \(.start)"' <<<"$turn"
  SESSION_STATUS=$(jq -r .session.status <<<"$turn")
}

TURN=$(post /v1/sessions "{\"channel\":\"chat\",\"language\":\"$LANGUAGE\",
  \"client\":{\"phone\":\"$PHONE\",\"name\":\"Local Tester\"},\"consents\":[\"sms\"]}")
SESSION_ID=$(jq -r .session.id <<<"$TURN")
echo "session $SESSION_ID (client $PHONE); type a number, text, or /quit"
show "$TURN"

while [[ $SESSION_STATUS == open ]]; do
  read -r -p "you: " INPUT || break
  [[ -z $INPUT ]] && continue
  # Tokens live 5 minutes: refresh before every call.
  TOKEN=$(get_token)
  if [[ $INPUT == /quit ]]; then
    post "/v1/sessions/$SESSION_ID/close" '{}' |
      jq -er 'if .status and (.code | not) then "session \(.status)" else error("close failed: \(tojson)") end'
    exit 0
  fi
  if [[ $INPUT =~ ^[0-9]+$ ]] && ((INPUT >= 1 && INPUT <= ${#REPLY_IDS[@]})); then
    BODY=$(jq -n --arg id "${REPLY_IDS[INPUT - 1]}" '{quick_reply_id: $id}')
  else
    BODY=$(jq -n --arg t "$INPUT" '{text: $t}')
  fi
  show "$(post "/v1/sessions/$SESSION_ID/messages" "$BODY")"
done
echo "session $SESSION_STATUS"

#!/usr/bin/env bash
# Walks through the API as the test company admin (run scripts/local_up.sh first):
#   A. catalogue: two resources, a service, opening hours (Mon-Fri 09:00-17:00); idempotent
#   B. optional: chat models in the model registry (CHAT_MODEL or ANTHROPIC_API_KEY)
#   C. booking as a client would: availability -> hold -> (slot_taken) -> book -> look up -> cancel
# Every request and response is printed, so you can repeat them with curl.
#
#   scripts/local_demo.sh                         # all of the above
#   CHAT_MODEL=anthropic:claude-haiku-5-5 scripts/local_demo.sh
#   CHAT_MODEL=ollama:llama3.1@http://localhost:11434 scripts/local_demo.sh
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
[[ -f "$ROOT/.local/env.sh" ]] || { echo "run scripts/local_up.sh first" >&2; exit 1; }
# shellcheck source=/dev/null
. "$ROOT/.local/env.sh"

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

# api METHOD PATH [JSON] [EXPECTED_STATUS]: prints the call and the response; the body goes
# to $BODY. Stops the demo unless the status is EXPECTED_STATUS (default: any 2xx).
api() {
  local method=$1 path=$2 data=${3:-} expected=${4:-2..} status
  printf '\033[1m%s %s\033[0m %s\n' "$method" "$path" "$data"
  local args=(-s -o "$ROOT/.local/last.json" -w '%{http_code}' -X "$method"
    -H "Authorization: Bearer $TOKEN" "$API$path")
  [[ -n $data ]] && args+=(-H 'Content-Type: application/json' -d "$data")
  status=$(curl "${args[@]}")
  BODY=$(cat "$ROOT/.local/last.json")
  printf '  -> %s ' "$status"
  if [[ -n $BODY ]]; then jq -c . <<<"$BODY" | cut -c1-400; else echo; fi
  if [[ ! $status =~ ^${expected}$ ]]; then
    printf '\033[1;31mexpected HTTP %s from %s %s, got %s\033[0m\n' "$expected" "$method" "$path" "$status" >&2
    exit 1
  fi
}

# --- A. Catalogue ------------------------------------------------------------------------
step "A. Catalogue (resources, service, opening hours)"
resource_id() { # name kind
  api GET "/v1/resources?limit=200"
  local id
  id=$(jq -r --arg n "$1" '.items[] | select(.name == $n) | .id' <<<"$BODY" | head -1)
  if [[ -z $id ]]; then
    api POST /v1/resources "{\"kind\":\"$2\",\"name\":\"$1\"}"
    id=$(jq -r .id <<<"$BODY")
  fi
  RESOURCE_ID=$id
}
resource_id "Dr. Popescu" person; R1=$RESOURCE_ID
resource_id "Dr. Ionescu" person; R2=$RESOURCE_ID

api GET "/v1/services?limit=200"
SID=$(jq -r '.items[] | select(.name == "Consultation") | .id' <<<"$BODY" | head -1)
if [[ -z $SID ]]; then
  api POST /v1/services '{"name":"Consultation","slot_type":"interval","duration_minutes":30,
    "buffer_minutes":0,"fee_amount":"150.00","fee_currency":"RON","fee_kind":"price"}'
  SID=$(jq -r .id <<<"$BODY")
fi
api PUT "/v1/services/$SID/resources" "{\"resource_ids\":[\"$R1\",\"$R2\"]}"

TODAY=$(date +%F)
for rid in "$R1" "$R2"; do
  api GET "/v1/resources/$rid/schedule-blocks"
  if [[ $(jq '.items | length' <<<"$BODY") == 0 ]]; then
    for weekday in 1 2 3 4 5; do # 1 = Monday; hours in the company zone (Europe/Bucharest)
      api POST "/v1/resources/$rid/schedule-blocks" \
        "{\"weekday\":$weekday,\"start\":\"09:00\",\"end\":\"17:00\",\"valid_from\":\"$TODAY\"}"
    done
  fi
done

# --- B. Chat models (optional) -----------------------------------------------------------
MODEL=${CHAT_MODEL:-${ANTHROPIC_API_KEY:+anthropic:claude-haiku-5-5}}
if [[ -n $MODEL ]]; then
  step "B. Model registry: $MODEL for every conversation node"
  provider=${MODEL%%:*}; rest=${MODEL#*:}; model=${rest%%@*}
  base_url=null; [[ $rest == *@* ]] && base_url="\"${rest#*@}\""
  escalation=null; [[ $provider == anthropic ]] && escalation='"claude-sonnet-5-5"'
  for node in detect_language_fallback understand_message match_service_fallback answer_question \
    classify_reply write_reply translate_pivot escalate handoff_summary; do
    api PUT "/v1/model-registry/$node" "{\"provider\":\"$provider\",\"model\":\"$model\",
      \"base_url\":$base_url,\"escalation_model\":$escalation}"
  done
  [[ $provider == anthropic ]] && echo "note: the API process needs ANTHROPIC_API_KEY (export it, rerun scripts/local_up.sh)"
else
  step "B. Model registry: skipped (set CHAT_MODEL or ANTHROPIC_API_KEY for free-text chat)"
fi

# --- C. Booking flow ---------------------------------------------------------------------
step "C1. Free slots (GET /v1/availability)"
api GET "/v1/availability?service_id=$SID&limit=3"
START=$(jq -r '.slots[0].start' <<<"$BODY")
RID=$(jq -r '.slots[0].resource_id' <<<"$BODY")
[[ $START != null ]] || { echo "no free slots: $(jq -r .none_reason <<<"$BODY")"; exit 1; }

step "C2. Hold the first slot for a client (POST /v1/holds)"
api POST /v1/holds "{\"service_id\":\"$SID\",\"resource_id\":\"$RID\",\"start\":\"$START\",
  \"client\":{\"phone\":\"+40712345678\",\"name\":\"Ion Test\"}}"
HOLD_ID=$(jq -r .id <<<"$BODY")

step "C3. Another client tries the same slot -> 409 slot_taken with alternatives"
api POST /v1/holds "{\"service_id\":\"$SID\",\"resource_id\":\"$RID\",\"start\":\"$START\",
  \"client\":{\"email\":\"other@example.invalid\"}}" 409

step "C4. Book the hold (POST /v1/appointments)"
api POST /v1/appointments "{\"hold_id\":\"$HOLD_ID\",\"consents\":[\"sms\"]}"
AID=$(jq -r .id <<<"$BODY"); REF=$(jq -r .reference_code <<<"$BODY")

step "C5. Look it up by reference, then cancel it"
api GET "/v1/appointments/by-reference/$REF"
api POST "/v1/appointments/$AID/cancel"

step "Done. IDs for your own calls"
cat <<EOF
  service  Consultation  $SID
  resource Dr. Popescu   $R1
  resource Dr. Ionescu   $R2

  . .local/env.sh
  curl -s -H "Authorization: Bearer \$TOKEN" "\$API/v1/availability?service_id=$SID" | jq
  scripts/local_chat.sh            # book through the assistant, as a client
  Swagger UI: $API/docs  (Authorize -> paste: echo \$TOKEN)
EOF

# Общие функции демо-проверок. Нужны только bash и curl.
API=${API:-http://127.0.0.1:8000}
MOCK=${MOCK:-http://127.0.0.1:8001}

new_key() { printf '%04x%04x-%04x-4%03x-a%03x-%04x%04x%04x' $RANDOM $RANDOM $RANDOM $((RANDOM % 4096)) $((RANDOM % 4096)) $RANDOM $RANDOM $RANDOM; }
post() { curl -sS --fail-with-body -X POST "$1" -H 'Content-Type: application/json' -H "Idempotency-Key: ${3:-$(new_key)}" -d "$2"; }
# Первое значение поля из JSON-ответа.
field() { grep -oE "\"$1\":(\"[^\"]*\"|[^,}]*)" | head -1 | cut -d: -f2- | tr -d '"'; }
balance() { curl -sS --fail "$API/api/history" | field balance_cents; }
operator_mode() { curl -sS --fail -o /dev/null -X PUT "$MOCK/admin/settings" -H 'Content-Type: application/json' -d "{\"webhook_mode\":\"$1\"}"; }
topup_field() { curl -sS --fail "$API/api/topups/$1" | field "$2"; }
wait_status() {
  for _ in $(seq 1 100); do [ "$(topup_field "$1" status)" = "$2" ] && return 0; sleep 0.1; done
  fail "пополнение $1 не стало $2 за 10 секунд"
}
fail() { echo "ОШИБКА: $*" >&2; exit 1; }
expect() { [ "$2" = "$3" ] || fail "$1: ожидали $3, получили $2"; echo "ok: $1 = $2"; }

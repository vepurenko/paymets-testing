#!/usr/bin/env bash
# Вебхук потерян -> сверка восстановила пополнение -> поздний вебхук ничего не меняет.
set -euo pipefail
. "$(dirname "$0")/common.sh"
trap 'operator_mode normal' EXIT

before=$(balance)
echo "Баланс до проверки: $before центов"

operator_mode drop
topup=$(post "$API/api/topups" '{"amount_cents":10000}')
id=$(field id <<<"$topup")
payment=$(field operator_payment_id <<<"$topup")
echo "Пополнение $id создано, оператор теряет вебхук"

# Если таймер успел раньше кнопки (409 или уже восстановлено), итог тот же.
post "$API/api/reconciliation/runs" '{}' >/dev/null 2>&1 || true
wait_status "$id" credited
expect "восстановлено сверкой" "$(topup_field "$id" recovered_by_reconciliation)" true
expect "баланс после сверки" "$(balance)" $((before + 10000))

for new_event_id in false true; do
  post "$MOCK/admin/payments/$payment/resend" "{\"new_event_id\":$new_event_id}" >/dev/null
done
sleep 2
expect "баланс после двух поздних вебхуков" "$(balance)" $((before + 10000))
echo "ПРОВЕРКА ПРОЙДЕНА"

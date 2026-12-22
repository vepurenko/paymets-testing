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

# 409 означает, что идёт сверка по таймеру: она могла прочитать список раньше, поэтому повторяем.
for _ in 1 2 3 4 5; do
  post "$API/api/reconciliation/runs" '{}' >/dev/null 2>&1 && break
  sleep 1
done
wait_status "$id" credited
expect "восстановлено сверкой" "$(topup_field "$id" recovered_by_reconciliation)" true
expect "баланс после сверки" "$(balance)" $((before + 10000))

for new_event_id in false true; do
  post "$MOCK/admin/payments/$payment/resend" "{\"new_event_id\":$new_event_id}" >/dev/null
done
sleep 2
expect "баланс после двух поздних вебхуков" "$(balance)" $((before + 10000))
echo "ПРОВЕРКА ПРОЙДЕНА"

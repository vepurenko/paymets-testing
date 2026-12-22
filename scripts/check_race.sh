#!/usr/bin/env bash
# На балансе $100, два одновременных заказа по $80: один оплачен, второй отклонён.
set -euo pipefail
. "$(dirname "$0")/common.sh"
operator_mode normal

# Доводим баланс ровно до $100: лишнее тратим, недостающее пополняем.
target=10000
while [ "$(balance)" -gt $target ]; do
  extra=$(($(balance) - target)); [ $extra -gt 1000000 ] && extra=1000000
  post "$API/api/orders" "{\"amount_cents\":$extra}" >/dev/null
done
if [ "$(balance)" -lt $target ]; then
  need=$((target - $(balance)))
  if [ $need -lt 100 ]; then  # пополнение не бывает меньше $1
    post "$API/api/orders" "{\"amount_cents\":100}" >/dev/null; need=$((need + 100))
  fi
  id=$(post "$API/api/topups" "{\"amount_cents\":$need}" | field id)
  wait_status "$id" credited
fi
expect "баланс перед гонкой" "$(balance)" $target

out=$(mktemp -d); trap 'rm -rf "$out"' EXIT
for n in 1 2; do post "$API/api/orders" '{"amount_cents":8000}' >"$out/$n" & done
wait
statuses=$(for n in 1 2; do field status <"$out/$n"; done | sort | xargs)
expect "статусы заказов" "$statuses" "paid rejected"
expect "причина отказа" "$(cat "$out"/* | grep -o insufficient_funds)" insufficient_funds
expect "баланс после гонки" "$(balance)" 2000
echo "ПРОВЕРКА ПРОЙДЕНА"

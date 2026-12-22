# Payments Recon

Магазин с внутренним балансом. Покупатель пополняет его через платёжного оператора и оплачивает с него заказы. Если сообщение оператора (вебхук) потерялось, сверка находит платёж и зачисляет его. Одна операция никогда не зачисляется дважды.

## Запуск

```bash
cp .env.example .env     # замените пароль и секрет
docker compose up --build
```

| Что | Адрес |
|---|---|
| Интерфейс | http://localhost:5173 |
| API магазина | http://localhost:8000/docs |
| Мок оператора | http://localhost:8001/docs |

Запуск без Docker описан в [CLAUDE.md](CLAUDE.md).

> Разработка шла на Windows без Docker, с PostgreSQL 16. Сборка через `docker compose` проверена отдельно на Linux: сервисы поднимаются, тесты и демо-скрипты проходят.

## Сценарий проверки

1. **Обычное пополнение.** Вкладка «Пополнение», сумма 100. Через секунду статус «Зачислено».
2. **Потерянный вебхук.** Переключите оператора:
   ```bash
   curl -X PUT http://localhost:8001/admin/settings -H 'Content-Type: application/json' -d '{"webhook_mode":"drop"}'
   ```
   Пополните ещё раз: статус остаётся «Ждём подтверждения».
3. **Сверка.** Вкладка «Сверка», «Сверить сейчас». Пополнение зачислено и выделено жёлтым. Без кнопки это сделает таймер, интервал 60 с.
4. **Заказ.** Вкладка «Заказ», сумма больше остатка. Заказ отклонён, баланс прежний.
5. **История.** Каждая строка показывает, что изменило баланс и каким он стал.

Верните оператора в обычный режим: та же команда с `"webhook_mode":"normal"`.

| Режим мока | Что делает |
|---|---|
| `normal` | Отправляет вебхук сразу |
| `drop` | Теряет вебхук |
| `delay` | Отправляет через `delay_seconds` секунд |
| `duplicate` | Отправляет один вебхук дважды одновременно |

`"payment_outcome":"failed"` делает новые платежи неуспешными. `POST /admin/payments/{id}/resend` повторяет вебхук.

## Автоматические проверки

| Команда | Что доказывает |
|---|---|
| `scripts/check_race.sh` | $100 и два одновременных заказа по $80: один оплачен, второй отклонён |
| `scripts/check_lost_webhook.sh` | Сверка восстанавливает пополнение, поздний вебхук не меняет баланс |
| `docker compose exec -T -e MOCK=http://mock-operator:8001 backend python - < scripts/burst.py` | 300 одновременных пополнений с двойными вебхуками зачислены по одному разу |
| `docker compose run --rm backend pytest -q` | Все тесты бэкенда, включая перезапуск API посреди всплеска |
| `docker compose run --rm mock-operator pytest -q` | Тесты мока |

Скрипты меняют демо-баланс. Тесты работают в отдельной базе `payments_test`.

## Как устроено

```
frontend ──> backend (2 воркера) ──> PostgreSQL <── reconciler (таймер)
               │      ▲                                 │
 создать платёж│      │вебхук                           │список операций
               └──> mock-operator <─────────────────────┘
```

| Файл в `backend/app` | За что отвечает |
|---|---|
| `ledger.py` | Единственное место, где меняется баланс |
| `webhooks.py` | Подпись, запись события, зачисление |
| `reconciliation.py` | Сверка: блокировка, окно, обход операций |
| `reconciler.py` | Процесс таймера |
| `topups.py`, `orders.py` | Создание пополнения и оплата заказа |

Почему так — [DECISIONS.md](DECISIONS.md). Что приняли без уточнения — [ASSUMPTIONS.md](ASSUMPTIONS.md).

## Если что-то сломалось

Логи: `docker compose logs -f backend reconciler mock-operator`.

Консоль базы: `docker compose exec postgres sh -c 'psql -U $POSTGRES_USER payments'`.

| Симптом | Куда смотреть |
|---|---|
| Пополнение не зачислено | `SELECT status, status_reason, operator_payment_id FROM topups WHERE id = '...'` |
| Дошёл ли вебхук | `SELECT result, deliveries_count FROM webhook_events WHERE operator_payment_id = '...'` |
| `result = 'error'` | Обработка сорвалась. Оператор повторит до 6 раз за минуту, потом зачислит сверка |
| `invalid_signature` | `WEBHOOK_SECRET` у магазина и мока различается |
| Сверка не восстанавливает | `SELECT * FROM reconciliation_runs ORDER BY id DESC LIMIT 5` |
| `needs_review` | Сумма, валюта или номер операции не совпали. Разбор вручную, деньги не зачислены |
| Ответы 503 | Перегрузка: исчерпан пул соединений или долго занята строка счёта |

Баланс должен совпадать с журналом. Запрос ничего не вернёт, если всё верно:

```sql
SELECT a.id, a.balance_cents, coalesce(sum(l.amount_cents), 0) AS ledger
FROM accounts a LEFT JOIN ledger_entries l ON l.account_id = a.id
GROUP BY a.id HAVING a.balance_cents <> coalesce(sum(l.amount_cents), 0);
```

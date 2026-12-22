# Payments Recon — тестовое задание Mad Devs

Магазин: покупатель пополняет внутренний баланс через платёжного оператора и оплачивает с баланса заказы.
Оператор сообщает о пополнениях вебхуками; вебхук может задержаться, потеряться или прийти во время рестарта.
Сервис обязан восстановить пропущенные пополнения сверкой с API оператора и не задвоить деньги.

## Стек
- backend/: Python 3.12, FastAPI, SQLAlchemy 2 (async, asyncpg), Alembic, pydantic v2, pytest + pytest-asyncio + httpx.
- mock-operator/: отдельный FastAPI-сервис, своя база `operator` в том же Postgres. Магазин ходит к нему только по HTTP.
- frontend/: Vite + React + TypeScript, без UI-фреймворков, fetch + простой polling.
- PostgreSQL 16. Всё запускается через docker compose.

## Команды
- Запуск всего: `docker compose up --build`
- Фронт: http://localhost:5173, API магазина: http://localhost:8000/docs, мок: http://localhost:8001/docs
- Тесты бэкенда (нужны поднятые postgres и mock-operator): `docker compose run --rm backend pytest -q`
- Миграции: `docker compose run --rm backend alembic upgrade head`
- Демо-проверки: `scripts/check_race.sh`, `scripts/check_lost_webhook.sh`

### Без Docker (Windows, Git Bash)
- PostgreSQL 16 лежит в `$LOCALAPPDATA/payments-recon`, запуск оттуда: `pgsql/bin/pg_ctl.exe -D data -l pg.log -w start`
- Окружение: `uv venv --python 3.12 .venv`, затем `uv pip install -r backend/requirements.txt -r mock-operator/requirements.txt`
- Адреса и пароли читаются из `.env` в корне (образец — `.env.example`). Перед запуском: `export PYTHONUTF8=1`
- `python` в PATH — заглушка Microsoft Store и зависает, всегда используй `../.venv/Scripts/python.exe`
- Из `backend/`: `-m alembic upgrade head`, `-m uvicorn app.main:app --port 8000` (без `--workers`: на Windows часть соединений зависает), `-m app.reconciler`, `-m pytest -q`
- Из `mock-operator/`: `-m uvicorn main:app --port 8001`

## Инварианты денег (нарушать нельзя)
1. Суммы — только целые центы (`BIGINT amount_cents`). Никаких float и Decimal в API и базе. Валюта одна: USD.
2. Источник правды — журнал операций `ledger_entries` (append-only, записи не меняются и не удаляются).
   `accounts.balance_cents` — кэш, меняется только в той же транзакции, что и запись в журнал, под блокировкой строки счёта.
   Всегда верно: balance_cents == SUM(ledger_entries.amount_cents) по счёту.
3. Зачисление пополнения идемпотентно. Одна функция `credit_topup(operator_payment_id, source)` для вебхука и для сверки.
   Уникальный индекс в журнале по (kind, ref_id) не даёт зачислить одну операцию оператора дважды.
   Повторный или поздний вебхук после сверки — не ошибка: отвечаем 200 и ничего не меняем.
4. Списание при оплате заказа атомарно: одна транзакция, `SELECT ... FOR UPDATE` по счёту, проверка остатка, запись в журнал, обновление кэша и статуса заказа.
   Нехватка средств — заказ `rejected` с причиной `insufficient_funds`, баланс не меняется.
5. Корректность денег обеспечивает только база (транзакции, блокировки, уникальные индексы). Никаких asyncio.Lock и in-memory флагов: в проде несколько воркеров.
6. Вебхук: проверка HMAC-SHA256 подписи по сырому телу (заголовок `X-Signature`), неверная подпись — 401. 2xx отвечаем только после commit.
   Каждый входящий вебхук пишем в `webhook_events` (operator_event_id уникален) с результатом обработки.
7. Сверка: забирает операции у оператора через API списка, для успешных и не зачисленных вызывает `credit_topup(..., source="reconciliation")` и ставит пополнению `recovered_by_reconciliation = true`.
   Одновременно идёт только одна сверка (`pg_try_advisory_lock`). Каждый запуск пишется в `reconciliation_runs`.
8. У каждой записи журнала есть `source`: `webhook` | `reconciliation` | `order_payment`. Пользователь в истории видит, что изменило баланс.

## Правила работы
- Неясное поведение не угадывай молча: выбери разумный вариант и допиши его в ASSUMPTIONS.md (одна строка: что, почему).
- Существенные решения — в DECISIONS.md.
- Перед тем как сказать «готово», запусти тесты и покажи вывод.
- Изменения денежной логики показывай суб-агенту payments-reviewer.
- Секреты только через .env (в git — .env.example). Не печатай значения секретов в выводе.
- Маленькие коммиты по этапам, сообщение на английском: `stage-N: что сделано`.

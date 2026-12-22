"""Счёт, пополнения, журнал, заказы, вебхуки, запуски сверки."""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = [
    """
    CREATE TABLE accounts (
        id BIGINT PRIMARY KEY,
        balance_cents BIGINT NOT NULL DEFAULT 0 CHECK (balance_cents >= 0),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "INSERT INTO accounts (id) VALUES (1)",
    """
    CREATE TABLE topups (
        id UUID PRIMARY KEY,
        account_id BIGINT NOT NULL REFERENCES accounts (id),
        idempotency_key UUID NOT NULL,
        amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
        status TEXT NOT NULL DEFAULT 'creating'
            CHECK (status IN ('creating', 'pending', 'credited', 'failed', 'needs_review')),
        status_reason TEXT,
        operator_payment_id TEXT UNIQUE,
        recovered_by_reconciliation BOOLEAN NOT NULL DEFAULT false,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        credited_at TIMESTAMPTZ,
        UNIQUE (account_id, idempotency_key),
        CHECK (status <> 'credited' OR (operator_payment_id IS NOT NULL AND credited_at IS NOT NULL))
    )
    """,
    "CREATE INDEX ix_topups_account_created ON topups (account_id, created_at DESC)",
    "CREATE INDEX ix_topups_open ON topups (created_at) WHERE status IN ('creating', 'pending')",
    """
    CREATE TABLE ledger_entries (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        account_id BIGINT NOT NULL REFERENCES accounts (id),
        kind TEXT NOT NULL,
        source TEXT NOT NULL,
        ref_id TEXT NOT NULL,
        amount_cents BIGINT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_ledger_kind_ref UNIQUE (kind, ref_id),
        CHECK (
            (kind = 'topup' AND source IN ('webhook', 'reconciliation') AND amount_cents > 0)
            OR (kind = 'order_payment' AND source = 'order_payment' AND amount_cents < 0)
        )
    )
    """,
    "CREATE INDEX ix_ledger_account ON ledger_entries (account_id, id DESC)",
    """
    CREATE FUNCTION ledger_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'ledger_entries is append-only';
    END
    $$
    """,
    """
    CREATE TRIGGER ledger_append_only BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_is_append_only()
    """,
    """
    CREATE TABLE orders (
        id UUID PRIMARY KEY,
        account_id BIGINT NOT NULL REFERENCES accounts (id),
        idempotency_key UUID NOT NULL,
        amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
        status TEXT NOT NULL CHECK (status IN ('paid', 'rejected')),
        reject_reason TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (account_id, idempotency_key),
        CHECK ((status = 'rejected') = (reject_reason IS NOT NULL))
    )
    """,
    "CREATE INDEX ix_orders_account_created ON orders (account_id, created_at DESC)",
    """
    CREATE TABLE webhook_events (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        operator_event_id TEXT UNIQUE,
        operator_payment_id TEXT,
        payload JSONB,
        result TEXT NOT NULL,
        deliveries_count BIGINT NOT NULL DEFAULT 1,
        received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        last_received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CHECK (operator_event_id IS NOT NULL OR result IN ('invalid_signature', 'invalid_payload'))
    )
    """,
    """
    CREATE TABLE reconciliation_runs (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        trigger TEXT NOT NULL CHECK (trigger IN ('timer', 'manual')),
        status TEXT NOT NULL DEFAULT 'running'
            CHECK (status IN ('running', 'completed', 'failed', 'interrupted')),
        started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        finished_at TIMESTAMPTZ,
        fetched_count BIGINT NOT NULL DEFAULT 0,
        recovered_count BIGINT NOT NULL DEFAULT 0,
        unmatched_count BIGINT NOT NULL DEFAULT 0,
        errors_count BIGINT NOT NULL DEFAULT 0,
        error TEXT
    )
    """,
]


def upgrade() -> None:
    # asyncpg не выполняет несколько команд в одном запросе, поэтому список.
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute(
        "DROP TABLE reconciliation_runs, webhook_events, orders, ledger_entries, topups, accounts"
    )
    op.execute("DROP FUNCTION ledger_is_append_only")

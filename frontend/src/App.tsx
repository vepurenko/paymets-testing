import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import {
  type History,
  type LedgerEntry,
  type Order,
  type Reconciliation,
  type Run,
  type Topup,
  money,
  parseCents,
  startReconciliation,
  time,
  usePolling,
  useSubmitAmount,
} from "./api";

const TOPUP_STATUS: Record<Topup["status"], string> = {
  creating: "Отправляем оператору",
  pending: "Ждём подтверждения",
  credited: "Зачислено",
  failed: "Не прошло",
  needs_review: "На ручной проверке",
};
const REASON: Record<string, string> = {
  declined_by_operator: "Оператор отклонил платёж.",
  rejected_by_operator: "Оператор не принял платёж.",
  not_found_at_operator: "Платёж не дошёл до оператора.",
  amount_or_currency_mismatch: "Сумма у оператора не совпала с вашей.",
  operator_payment_id_mismatch: "Оператор прислал другой платёж.",
};
const ORDER_STATUS: Record<Order["status"], string> = { paid: "Оплачен", rejected: "Отклонён" };
const SOURCE: Record<LedgerEntry["source"], string> = {
  webhook: "Пополнение, сообщил оператор",
  reconciliation: "Пополнение, нашла сверка",
  order_payment: "Оплата заказа",
};
const RUN_STATUS: Record<Run["status"], string> = {
  running: "Идёт",
  completed: "Завершена",
  failed: "Не удалась",
  interrupted: "Прервана",
};
const PAGES = { topup: "Пополнение", order: "Заказ", history: "История", recon: "Сверка" };
type Page = keyof typeof PAGES;

function useRoute(): [Page, string | undefined] {
  const [hash, setHash] = useState(location.hash);
  useEffect(() => {
    const update = () => setHash(location.hash);
    addEventListener("hashchange", update);
    return () => removeEventListener("hashchange", update);
  }, []);
  const [, page = "", id] = hash.split("/");
  return [page in PAGES ? (page as Page) : "topup", id];
}

export function App() {
  const [page, id] = useRoute();
  const { data, offline } = usePolling<History>("/api/history");
  return (
    <div className="book">
      <header>
        <p className="balance-label">На балансе</p>
        <p className="balance">{data ? money(data.balance_cents) : "…"}</p>
        <nav aria-label="Разделы">
          {(Object.keys(PAGES) as Page[]).map((key) => (
            <a key={key} href={`#/${key}`} aria-current={key === page ? "page" : undefined}>
              {PAGES[key]}
            </a>
          ))}
        </nav>
      </header>
      {offline && (
        <p className="notice" role="status">
          Нет связи с магазином. Показаны последние полученные данные.
        </p>
      )}
      <main>
        {page === "topup" && <TopupPage id={id} />}
        {page === "order" && <OrderPage />}
        {page === "history" && data && <HistoryPage history={data} />}
        {page === "recon" && <ReconciliationPage />}
      </main>
    </div>
  );
}

function AmountForm(props: {
  label: string;
  action: string;
  initial: string;
  minCents: number;
  onSubmit: (cents: number) => Promise<void>;
}) {
  const [text, setText] = useState(props.initial);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault();
    const cents = parseCents(text);
    if (cents === null || cents < props.minCents || cents > 1_000_000) {
      setError(`Введите сумму от ${money(props.minCents)} до ${money(1_000_000)}.`);
      return;
    }
    setError("");
    setBusy(true);
    try {
      await props.onSubmit(cents);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={submit} noValidate>
      <label htmlFor="amount">{props.label}</label>
      <div className="amount">
        <span aria-hidden="true">$</span>
        <input
          id="amount"
          inputMode="decimal"
          autoComplete="off"
          value={text}
          onChange={(event) => setText(event.target.value)}
          aria-invalid={error !== ""}
          aria-describedby="amount-error"
        />
        <button disabled={busy}>{props.action}</button>
      </div>
      <p id="amount-error" className="error" role="alert">
        {error}
      </p>
    </form>
  );
}

function TopupPage({ id }: { id?: string }) {
  const submit = useSubmitAmount<Topup>("/api/topups");
  return (
    <>
      <h1>Пополнить баланс</h1>
      <AmountForm
        label="Сумма пополнения"
        action="Пополнить"
        initial="100"
        minCents={100}
        onSubmit={async (cents) => {
          const topup = await submit(cents);
          location.hash = `#/topup/${topup.id}`;
        }}
      />
      {id && <TopupStatus key={id} id={id} />}
    </>
  );
}

function TopupStatus({ id }: { id: string }) {
  const { data: topup } = usePolling<Topup>(`/api/topups/${id}`);
  if (!topup) return null;
  const waiting = topup.status === "creating" || topup.status === "pending";
  return (
    <section className={`receipt ${topup.status}`} aria-live="polite">
      <h2>{TOPUP_STATUS[topup.status]}</h2>
      <p className="receipt-amount">{money(topup.amount_cents)}</p>
      <p>
        {waiting &&
          "Страницу можно закрыть: если сообщение оператора потеряется, платёж найдёт сверка."}
        {topup.status === "credited" &&
          (topup.recovered_by_reconciliation ? (
            <mark>Сообщение оператора не дошло, платёж нашла сверка.</mark>
          ) : (
            "Оператор подтвердил платёж."
          ))}
        {topup.status_reason && REASON[topup.status_reason]}
      </p>
    </section>
  );
}

function OrderPage() {
  const submit = useSubmitAmount<Order>("/api/orders");
  const [order, setOrder] = useState<Order | null>(null);
  return (
    <>
      <h1>Оплатить заказ</h1>
      <AmountForm
        label="Сумма заказа"
        action="Оплатить"
        initial="80"
        minCents={1}
        onSubmit={async (cents) => setOrder(await submit(cents))}
      />
      {order && (
        <section
          className={`receipt ${order.status === "paid" ? "credited" : "failed"}`}
          aria-live="polite"
        >
          <h2>{ORDER_STATUS[order.status]}</h2>
          <p className="receipt-amount">{money(order.amount_cents)}</p>
          <p>
            {order.status === "paid" ? (
              "Сумма списана с баланса."
            ) : (
              <>
                На балансе не хватает денег, списания не было. <a href="#/topup">Пополнить баланс</a>
              </>
            )}
          </p>
        </section>
      )}
    </>
  );
}

function Table(props: { head: string[]; empty: string; children: ReactNode[] }) {
  if (props.children.length === 0) return <p className="empty">{props.empty}</p>;
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {props.head.map((title) => (
              <th key={title} scope="col">
                {title}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{props.children}</tbody>
      </table>
    </div>
  );
}

function HistoryPage({ history }: { history: History }) {
  // Остаток после каждой операции восстанавливаем от текущего баланса назад.
  let balance = history.balance_cents;
  const lines = history.ledger.map((entry) => {
    const after = balance;
    balance -= entry.amount_cents;
    return { ...entry, after };
  });
  return (
    <>
      <h1>Что изменило баланс</h1>
      <Table head={["Когда", "Операция", "Сумма", "Остаток"]} empty="Операций пока нет. Начните с пополнения.">
        {lines.map((line) => (
          <tr key={line.id}>
            <td>{time(line.created_at)}</td>
            <td>
              {line.source === "reconciliation" ? <mark>{SOURCE[line.source]}</mark> : SOURCE[line.source]}
            </td>
            <td className={line.amount_cents > 0 ? "plus" : "minus"}>
              {line.amount_cents > 0 && "+"}
              {money(line.amount_cents)}
            </td>
            <td>{money(line.after)}</td>
          </tr>
        ))}
      </Table>
      <h2>Пополнения</h2>
      <Table head={["Создано", "Статус", "Сумма"]} empty="Пополнений пока нет.">
        {history.topups.map((topup) => (
          <TopupRow key={topup.id} topup={topup} />
        ))}
      </Table>
      <h2>Заказы</h2>
      <Table head={["Создан", "Статус", "Сумма"]} empty="Заказов пока нет.">
        {history.orders.map((order) => (
          <tr key={order.id}>
            <td>{time(order.created_at)}</td>
            <td className={order.status === "rejected" ? "minus" : undefined}>
              {ORDER_STATUS[order.status]}
              {order.reject_reason && ": не хватило денег"}
            </td>
            <td>{money(order.amount_cents)}</td>
          </tr>
        ))}
      </Table>
    </>
  );
}

function TopupRow({ topup }: { topup: Topup }) {
  return (
    <tr>
      <td>{time(topup.created_at)}</td>
      <td className={topup.status === "failed" ? "minus" : undefined}>
        {topup.recovered_by_reconciliation ? (
          <mark>Восстановлено сверкой</mark>
        ) : (
          TOPUP_STATUS[topup.status]
        )}
      </td>
      <td>{money(topup.amount_cents)}</td>
    </tr>
  );
}

function ReconciliationPage() {
  const { data } = usePolling<Reconciliation>("/api/reconciliation");
  const [result, setResult] = useState("");
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true);
    try {
      const done = await startReconciliation();
      setResult(
        done.status !== "completed"
          ? "Сверка не удалась: оператор не ответил. Повторите через минуту."
          : done.recovered_count > 0
            ? `Восстановлено пополнений: ${done.recovered_count}.`
            : "Пропущенных пополнений нет.",
      );
    } catch (failure) {
      setResult((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <h1>Сверка с оператором</h1>
      <p className="lead">
        Сверка находит платежи, о которых оператор не смог сообщить, и зачисляет их. Она
        запускается сама, но можно не ждать.
      </p>
      <button onClick={run} disabled={busy}>
        Сверить сейчас
      </button>
      <p role="status" className="result">
        {result}
      </p>
      {data && (
        <>
          <h2>Восстановленные пополнения</h2>
          <Table head={["Создано", "Статус", "Сумма"]} empty="Сверка пока ничего не восстанавливала.">
            {data.recovered_topups.map((topup) => (
              <TopupRow key={topup.id} topup={topup} />
            ))}
          </Table>
          <h2>Последние сверки</h2>
          <Table
            head={["Начата", "Запуск", "Итог", "Проверено", "Восстановлено", "Ошибок"]}
            empty="Сверок ещё не было."
          >
            {data.runs.map((run) => (
              <tr key={run.id}>
                <td>{time(run.started_at)}</td>
                <td>{run.trigger === "timer" ? "По таймеру" : "Вручную"}</td>
                <td className={run.status === "failed" ? "minus" : undefined}>
                  {RUN_STATUS[run.status]}
                </td>
                <td>{run.fetched_count}</td>
                <td>{run.recovered_count}</td>
                <td>{run.errors_count}</td>
              </tr>
            ))}
          </Table>
        </>
      )}
    </>
  );
}

import { useCallback, useEffect, useRef, useState } from "react";

export type Topup = {
  id: string;
  amount_cents: number;
  status: "creating" | "pending" | "credited" | "failed" | "needs_review";
  status_reason: string | null;
  recovered_by_reconciliation: boolean;
  created_at: string;
  credited_at: string | null;
};
export type Order = {
  id: string;
  amount_cents: number;
  status: "paid" | "rejected";
  reject_reason: string | null;
  created_at: string;
};
export type LedgerEntry = {
  id: number;
  source: "webhook" | "reconciliation" | "order_payment";
  amount_cents: number;
  created_at: string;
};
export type History = {
  balance_cents: number;
  topups: Topup[];
  orders: Order[];
  ledger: LedgerEntry[];
};
export type Run = {
  id: number;
  trigger: "timer" | "manual";
  status: "running" | "completed" | "failed" | "interrupted";
  started_at: string;
  fetched_count: number;
  recovered_count: number;
  errors_count: number;
};
export type Reconciliation = { runs: Run[]; recovered_topups: Topup[] };

/** final: сервер дал окончательный ответ, повторять с тем же ключом незачем. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly final: boolean,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError("Нет связи с магазином. Повторите: деньги не спишутся дважды.", false);
  }
  if (response.ok) return response.json();
  if (response.status >= 500)
    throw new ApiError("Магазин сейчас не отвечает. Повторите: деньги не спишутся дважды.", false);
  const body = await response.json().catch(() => null);
  throw new ApiError(body?.detail?.message ?? "Проверьте сумму и попробуйте снова.", true);
}

export const get = <T,>(path: string) => request<T>(path);

export const startReconciliation = () =>
  request<Run>("/api/reconciliation/runs", { method: "POST" });

/**
 * Отправка суммы с ключом идемпотентности. Ключ живёт, пока исход неизвестен:
 * повтор после обрыва связи не создаст второй платёж.
 */
export function useSubmitAmount<T>(path: string) {
  const attempt = useRef<{ key: string; amount: number } | null>(null);
  return useCallback(
    async (amount: number) => {
      if (attempt.current?.amount !== amount)
        attempt.current = { key: crypto.randomUUID(), amount };
      try {
        const result = await request<T>(path, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": attempt.current.key },
          body: JSON.stringify({ amount_cents: amount }),
        });
        attempt.current = null;
        return result;
      } catch (error) {
        if (error instanceof ApiError && error.final) attempt.current = null;
        throw error;
      }
    },
    [path],
  );
}

/** Опрос раз в секунду. path = null останавливает опрос. */
export function usePolling<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    if (!path) return;
    let timer: number;
    let stopped = false;
    const tick = async () => {
      try {
        const next = await get<T>(path);
        if (stopped) return;
        setData(next);
        setOffline(false);
      } catch {
        if (!stopped) setOffline(true);
      }
      if (!stopped) timer = window.setTimeout(tick, 1000);
    };
    tick();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [path]);
  return { data, offline };
}

/** «12,5» или «12.50» в целые центы, без дробных чисел. */
export function parseCents(text: string): number | null {
  const match = /^(\d{1,7})(?:[.,](\d{1,2}))?$/.exec(text.trim());
  if (!match) return null;
  return Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0"));
}

export function money(cents: number): string {
  const abs = Math.abs(cents);
  const dollars = String(Math.trunc(abs / 100)).replace(/\B(?=(\d{3})+$)/g, "\u202f");
  return `${cents < 0 ? "−" : ""}$${dollars}.${String(abs % 100).padStart(2, "0")}`;
}

export const time = (iso: string) =>
  new Date(iso).toLocaleString("ru", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });

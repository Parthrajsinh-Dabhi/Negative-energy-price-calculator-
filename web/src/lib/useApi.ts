import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api/client";
import type { ApiErrorBody } from "../api/types";

export const UNEXPECTED: ApiErrorBody = {
  error: "client",
  message_de: "Etwas ist schiefgelaufen. Bitte laden Sie die Seite neu.",
  message_en: "Something went wrong. Please reload the page.",
};

export function toErrorBody(e: unknown): ApiErrorBody {
  return e instanceof ApiError ? e.body : UNEXPECTED;
}

const isAbort = (e: unknown) => e instanceof DOMException && e.name === "AbortError";

export interface ApiState<T> {
  data: T | null;
  error: ApiErrorBody | null;
  loading: boolean;
  reload: () => void;
}

/**
 * Run an API call when `key` changes (pass null to skip). Earlier requests are aborted, so a slow answer for
 * an old input never overwrites a newer one.
 */
export function useApi<T>(key: string | null, call: (signal: AbortSignal) => Promise<T>): ApiState<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<ApiErrorBody | null>(null);
  const [loading, setLoading] = useState(key !== null);
  const [tick, setTick] = useState(0);
  const callRef = useRef(call);
  callRef.current = call;

  useEffect(() => {
    if (key === null) {
      setLoading(false);
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    setError(null);
    callRef
      .current(ctrl.signal)
      .then((d) => {
        if (!ctrl.signal.aborted) {
          setData(d);
          setLoading(false);
        }
      })
      .catch((e: unknown) => {
        if (isAbort(e) || ctrl.signal.aborted) return;
        setError(toErrorBody(e));
        setLoading(false);
      });
    return () => ctrl.abort();
  }, [key, tick]);

  const reload = useCallback(() => setTick((n) => n + 1), []);
  return { data, error, loading, reload };
}

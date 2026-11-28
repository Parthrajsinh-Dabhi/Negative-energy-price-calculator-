/**
 * Typed client for every endpoint of docs/APP_SPEC.md section D. Base URL "/api" (Vite proxies it to
 * http://127.0.0.1:8000 in development; in production uvicorn serves API and front end together).
 * In demo mode (lib/mode.ts) requests are answered from src/fixtures by ./mock.ts.
 */
import { isMockMode } from "../lib/mode";
import type {
  ApiErrorBody,
  BacktestJob,
  BacktestRequest,
  BacktestResult,
  ForecastResponse,
  HealthResponse,
  LoadUploadResponse,
  PlanRequest,
  PlanResponse,
  PricesResponse,
  ReferencesResponse,
  SamplesResponse,
  Site,
  TrustResponse,
} from "./types";

export const API_BASE = "/api";

export class ApiError extends Error {
  readonly status: number;
  readonly body: ApiErrorBody;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message_en || body.error);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

export const NETWORK_ERROR: ApiErrorBody = {
  error: "network",
  message_de: "Keine Verbindung zum Rechenserver. Bitte prüfen Sie, ob das Programm läuft, und versuchen Sie es erneut.",
  message_en: "Cannot reach the planning server. Please check that it is running and try again.",
};

const UNKNOWN_ERROR: ApiErrorBody = {
  error: "unknown",
  message_de: "Unerwartete Antwort vom Server. Bitte versuchen Sie es später erneut.",
  message_en: "Unexpected response from the server. Please try again later.",
};

function isErrorBody(x: unknown): x is ApiErrorBody {
  return typeof x === "object" && x !== null && "error" in x && "message_de" in x && "message_en" in x;
}

export interface RequestOptions {
  signal?: AbortSignal;
}

type Body = { json: unknown } | { form: FormData } | undefined;

async function request<T>(method: "GET" | "POST", path: string, body: Body, opts: RequestOptions = {}): Promise<T> {
  if (isMockMode()) {
    const { mockRequest } = await import("./mock");
    return mockRequest<T>(method, path, body && "json" in body ? body.json : body?.form, opts.signal);
  }
  const init: RequestInit = { method, signal: opts.signal, headers: { Accept: "application/json" } };
  if (body && "json" in body) {
    init.headers = { ...init.headers, "Content-Type": "application/json" };
    init.body = JSON.stringify(body.json);
  } else if (body && "form" in body) {
    init.body = body.form;
  }
  let res: Response;
  try {
    res = await fetch(API_BASE + path, init);
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError(0, NETWORK_ERROR);
  }
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    throw new ApiError(res.status, res.ok ? UNKNOWN_ERROR : { ...UNKNOWN_ERROR, error: `http_${res.status}` });
  }
  if (!res.ok) throw new ApiError(res.status, isErrorBody(data) ? data : { ...UNKNOWN_ERROR, error: `http_${res.status}` });
  return data as T;
}

function query(params: Record<string, string | number | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined) q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

export const api = {
  /** GET /api/health */
  health: (o?: RequestOptions) => request<HealthResponse>("GET", "/health", undefined, o),

  /** GET /api/samples: the five reference sites with labels */
  samples: (o?: RequestOptions) => request<SamplesResponse>("GET", "/samples", undefined, o),

  /** GET /api/references: commodity and rule defaults with source and date */
  references: (o?: RequestOptions) => request<ReferencesResponse>("GET", "/references", undefined, o),

  /** GET /api/prices?start=&end= (dates YYYY-MM-DD, local) */
  prices: (start: string, end: string, o?: RequestOptions) =>
    request<PricesResponse>("GET", `/prices${query({ start, end })}`, undefined, o),

  /** POST /api/plan */
  plan: (req: PlanRequest, o?: RequestOptions) => request<PlanResponse>("POST", "/plan", { json: req }, o),

  /** POST /api/backtest: starts a background job; poll with `backtest(id)` */
  startBacktest: (req: BacktestRequest, o?: RequestOptions) =>
    request<BacktestJob>("POST", "/backtest", { json: req }, o),

  /**
   * GET /api/backtest/sample/{id}: the back-calculation of a sample site (precomputed on the server). Answers
   * with a job (poll it like any other) or directly with the result; `asJob` makes both a job.
   */
  sampleBacktest: (id: string, o?: RequestOptions) =>
    request<BacktestJob | BacktestResult>("GET", `/backtest/sample/${encodeURIComponent(id)}`, undefined, o),

  /** GET /api/backtest/{id} */
  backtest: (id: string, o?: RequestOptions) =>
    request<BacktestJob>("GET", `/backtest/${encodeURIComponent(id)}`, undefined, o),

  /**
   * POST /api/load-upload (multipart): `file` = 15-min load CSV, `site` = site JSON, `start`/`end` = backtest
   * period. Returns the parsed base-load summary and the id of the backtest it started.
   */
  uploadLoad: (file: File, site: Site, start: string, end: string, o?: RequestOptions) => {
    const form = new FormData();
    form.append("file", file);
    form.append("site", JSON.stringify(site));
    form.append("start", start);
    form.append("end", end);
    return request<LoadUploadResponse>("POST", "/load-upload", { form }, o);
  },

  /** GET /api/forecast?days=7 */
  forecast: (days = 7, o?: RequestOptions) =>
    request<ForecastResponse>("GET", `/forecast${query({ days })}`, undefined, o),

  /** GET /api/trust */
  trust: (o?: RequestOptions) => request<TrustResponse>("GET", "/trust", undefined, o),
};

/** Poll a backtest job until it is done or failed. */
export async function waitForBacktest(
  id: string,
  onProgress: (job: BacktestJob) => void,
  opts: RequestOptions & { intervalMs?: number } = {},
): Promise<BacktestJob> {
  const interval = opts.intervalMs ?? 1500;
  for (;;) {
    const job = await api.backtest(id, opts);
    onProgress(job);
    if (job.status === "done") return job;
    if (job.status === "error") throw new ApiError(500, job.error ?? UNKNOWN_ERROR);
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(resolve, interval);
      opts.signal?.addEventListener("abort", () => {
        clearTimeout(timer);
        reject(new DOMException("aborted", "AbortError"));
      });
    });
  }
}

/** A finished job from a bare result; a job is passed through. */
export function asJob(x: BacktestJob | BacktestResult, id = "sample"): BacktestJob {
  if ("status" in x) return x;
  return { id, status: "done", progress: 1, result: x };
}

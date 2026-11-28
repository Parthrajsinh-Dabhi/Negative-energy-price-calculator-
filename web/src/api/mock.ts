/**
 * Demo mode: answers API requests from the fixtures in src/fixtures (loaded lazily, so they are not
 * part of the main bundle). The plan fixtures are real API output (tests/api/gen_web_fixtures.py) for the
 * sample cement mill and the sample 1 MW CHP on Sat 28 / Sun 29 Nov 2026 (Saturday published, Sunday forecast).
 */
import { ApiError } from "./client";
import type {
  BacktestJob,
  LoadUploadResponse,
  PlanRequest,
  PlanResponse,
  PricesResponse,
  Role,
} from "./types";

const DELAY_MS = 350;

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener("abort", () => {
      clearTimeout(timer);
      reject(new DOMException("aborted", "AbortError"));
    });
  });
}

const notFound = (path: string) =>
  new ApiError(404, {
    error: "not_found",
    message_de: `Diese Funktion gibt es im Demo-Modus nicht (${path}).`,
    message_en: `Not available in demo mode (${path}).`,
  });

async function planFixture(role: Role): Promise<PlanResponse> {
  const mod = role === "chp" ? await import("../fixtures/plan_chp.json") : await import("../fixtures/plan_consumer.json");
  return mod.default as unknown as PlanResponse;
}

async function backtestFixture(role: Role): Promise<BacktestJob> {
  const mod = role === "chp" ? await import("../fixtures/backtest_chp.json") : await import("../fixtures/backtest.json");
  return mod.default as unknown as BacktestJob;
}

function roleOf(body: unknown): Role {
  const site = (body as Partial<PlanRequest> | undefined)?.site;
  return site?.role === "chp" ? "chp" : "consumer";
}

async function route(method: string, path: string, body: unknown): Promise<unknown> {
  const [p] = path.split("?");
  if (method === "GET") {
    switch (p) {
      case "/health":
        return { status: "ok", version: "demo" };
      case "/samples":
        return (await import("../fixtures/samples.json")).default;
      case "/references":
        return (await import("../fixtures/references.json")).default;
      case "/forecast":
        return (await import("../fixtures/forecast.json")).default;
      case "/trust":
        return (await import("../fixtures/trust.json")).default;
      case "/prices": {
        const plan = await planFixture("consumer");
        const prices: PricesResponse = {
          t: plan.series.t,
          price: plan.series.price,
          is_forecast: plan.series.is_forecast,
          source: plan.source.prices,
          license: plan.source.prices_license,
          fetched_at: plan.source.prices_fetched_at ?? plan.generated_at,
          from_cache: plan.source.from_cache,
          published_until: plan.source.published_until,
        };
        return prices;
      }
    }
    const sample = p?.match(/^\/backtest\/sample\/([a-z0-9_]+)$/);
    if (sample?.[1]) {
      const samples = (await import("../fixtures/samples.json")).default as unknown as Record<string, { role: Role }>;
      const entry = samples[sample[1]];
      if (!entry) throw notFound(`GET ${p}`);
      return backtestFixture(entry.role);
    }
    const job = p?.match(/^\/backtest\/(consumer|chp)$/);
    if (job?.[1]) return backtestFixture(job[1] as Role);
  }
  if (method === "POST") {
    switch (p) {
      case "/plan":
        return planFixture(roleOf(body));
      case "/backtest": {
        const started: BacktestJob = { id: roleOf(body), status: "running", progress: 0 };
        return started;
      }
      case "/load-upload": {
        const form = body as FormData;
        const file = form.get("file");
        const text = file instanceof File ? await file.text() : "";
        const rows = Math.max(0, text.split(/\r?\n/).filter((l) => l.trim()).length - 1);
        const res: LoadUploadResponse = {
          summary: {
            rows,
            start: "2025-12-01T00:00:00+01:00",
            end: "2026-11-27T00:00:00+01:00",
            step_minutes: 15,
            mean_kw: 7480,
            peak_kw: 8590,
            energy_mwh: 64800,
            column_used: "Leistung [kW]",
            unit_detected: "kW",
          },
          backtest_id: "consumer",
        };
        return res;
      }
    }
  }
  throw notFound(`${method} ${p ?? path}`);
}

export async function mockRequest<T>(method: string, path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  await wait(DELAY_MS, signal);
  return (await route(method, path, body)) as T;
}

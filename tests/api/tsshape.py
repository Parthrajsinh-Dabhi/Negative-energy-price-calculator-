"""Minimal structural checker mirroring the interfaces of web/src/api/types.ts.

Schema language: "str", "iso" (ISO timestamp with offset), "date", "num", "int", "bool", "any";
a tuple = union (None allowed as a member); a list [schema] = array of schema; a dict = object with
required keys ("key?" = optional); {"*": schema} = record of schema (named keys next to "*" are checked
too). Objects are strict: a key the schema does not declare is an error (types.ts must declare every field
the API sends), except in records and in objects marked {"...": True} (open parameter bags).
"""

from __future__ import annotations

import math
import re

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?[+-]\d{2}:\d{2}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def check(value, schema, path: str = "$") -> list[str]:
    errs: list[str] = []
    _check(value, schema, path, errs)
    return errs


def _ok_scalar(value, kind: str) -> bool:
    if kind == "any":
        return True
    if kind == "str":
        return isinstance(value, str)
    if kind == "iso":
        return isinstance(value, str) and bool(ISO_RE.match(value))
    if kind == "date":
        return isinstance(value, str) and bool(DATE_RE.match(value))
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "num":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if kind.startswith("="):
        return value in kind[1:].split("|")
    raise ValueError(kind)


def _check(value, schema, path, errs):
    if isinstance(schema, tuple):
        sub = []
        for s in schema:
            if s is None:
                if value is None:
                    return
                continue
            e: list[str] = []
            _check(value, s, path, e)
            if not e:
                return
            sub.append(e[0])
        errs.append(f"{path}: {value!r:.80} matches none of {schema} ({'; '.join(sub)[:200]})")
        return
    if isinstance(schema, str):
        if not _ok_scalar(value, schema):
            errs.append(f"{path}: expected {schema}, got {value!r:.80}")
        return
    if isinstance(schema, list):
        if not isinstance(value, list):
            errs.append(f"{path}: expected array, got {type(value).__name__}")
            return
        for i, v in enumerate(value):
            _check(v, schema[0], f"{path}[{i}]", errs)
        return
    if isinstance(schema, dict):
        if not isinstance(value, dict):
            errs.append(f"{path}: expected object, got {type(value).__name__}")
            return
        if "*" in schema:
            for k, v in value.items():
                _check(v, schema["*"], f"{path}.{k}", errs)
        elif not schema.get("..."):
            declared = {k.rstrip("?") for k in schema}
            for k in value:
                if k not in declared:
                    errs.append(f"{path}: key {k!r} is not declared in types.ts")
        for key, sub in schema.items():
            if key in ("*", "..."):
                continue
            optional = key.endswith("?")
            k = key.rstrip("?")
            if k not in value:
                if not optional:
                    errs.append(f"{path}: missing key {k!r}")
                continue
            _check(value[k], sub, f"{path}.{k}", errs)
        return
    raise TypeError(schema)


NUM_OR_NULL = ("num", None)
SCALAR_PARAM = ("num", "str", "bool", None)

ASSUMPTION = {"key": "str", "value": ("num", "str"), "unit": "str", "source": "str", "source_de?": "str", "as_of": "str", "user_set": "bool"}
REFERENCE_VALUE = {"value": ("num", "str"), "unit": "str", "as_of": "str", "source": "str", "source_de?": "str"}
ERROR_BODY = {"error": "str", "message_de": "str", "message_en": "str", "details?": "any"}

PLAN_SOURCE = {"name": "str", "fetched_at": ("iso", None), "license": "str",
               "prices": "str", "prices_license": "str", "prices_fetched_at": ("iso", None), "published_until": "iso",
               "forecast": ("str", None), "forecast_made_at": ("iso", None), "weather": ("str", None),
               "weather_fetched_at": ("iso", None), "from_cache": "bool"}
COST_SIDE = {"components": {"*": "num"}, "total": "num", "kpis": {"*": "num"}}
PLAN_BLOCK = {"asset_id": "str", "asset_name": "str", "asset_name_de": "str", "start": "iso", "end": "iso",
              "avg_price_eur_mwh": "num", "energy_kwh": "num", "reason": "str", "reason_en": "str", "reason_de": "str"}
PLAN_RESPONSE = {
    "site_name": "str",
    "role": "=consumer|chp",
    "generated_at": "iso",
    "source": PLAN_SOURCE,
    "horizon": {"start": "iso", "end": "iso", "steps": "int", "forecast_steps": "int"},
    "answer": {
        "saving_eur": "num",
        "saving_range_eur": (["num"], None),
        "compare_to": "=usual|heat_led",
        "blocks": [PLAN_BLOCK],
        "guarantees": [{"key": "str", "ok": "bool", "params": {"*": SCALAR_PARAM}}],
        "kept_usual": "bool",
        "cash_saving_eur": "num",
        "saving_note_en": "str",
        "saving_note_de": "str",
    },
    "headline_en": "str",
    "headline_de": "str",
    "series": {"t": ["iso"], "price": [NUM_OR_NULL], "is_forecast": ["bool"], "price_p10?": [NUM_OR_NULL],
               "price_p90?": [NUM_OR_NULL], "plan": {"*": [NUM_OR_NULL]}, "baseline": {"*": [NUM_OR_NULL]}},
    "costs": {"plan": COST_SIDE, "baseline": COST_SIDE, "delta": {"components": {"*": "num"}, "total": "num"}},
    "explain": {"t": ["iso"], "reason": ["str"], "*": [("str", "num", None)]},
    "chp?": ({"subsidy": {"cap_hours": "num", "used_ytd": "num", "remaining": "num", "plan_hours": "num",
                          "projected_year_end": "num", "shadow_price_eur_mwh": "num", "note": "str"}}, None),
    "assumptions": [ASSUMPTION],
    "warnings": ["str"],
    "warnings_de?": ["str"],
    "violations": ["str"],
    "solve_seconds": "num",
    "status": "str",
    "shadow_price_eur_mwh": "num",
}

SAMPLE_ENTRY = {"label_de": "str", "label_en": "str", "description_de": "str", "description_en": "str",
                "role": "=consumer|chp", "site": {"role": "=consumer|chp", "name": "str", "...": True}}
REFERENCES_RESPONSE = {"rules_as_of": "str", "commodities": {"*": REFERENCE_VALUE}, "kwkg_hours_cap": {"*": "num"},
                       "defaults": {"*": REFERENCE_VALUE}, "sources": {"*": "str"},
                       "sources_de": {"*": "str"}}
PRICES_RESPONSE = {"t": ["iso"], "price": [NUM_OR_NULL], "is_forecast": ["bool"], "source": "str", "license": "str",
                   "fetched_at": "iso", "from_cache": "bool", "published_until": "iso"}
FORECAST_RESPONSE = {
    "generated_at": "iso", "model": "str", "source": "str", "last_published_day?": ("str", None), "t": ["iso"],
    "p10": [NUM_OR_NULL],
    "p50": [NUM_OR_NULL], "p90": [NUM_OR_NULL], "prob_negative": [NUM_OR_NULL], "lead_days": ["num"],
    "daily": [{"date": "date", "min_p50": "num", "max_p50": "num", "likely_negative_hours": "num",
               "likely_negative_windows?": [{"start": "iso", "end": "iso"}],
               "best_window": ({"start": "iso", "end": "iso", "avg_p50": "num"}, None)}],
}
BACKTEST_RESULT = {
    "site_name": "str", "role": "=consumer|chp", "start": "date", "end": "date", "generated_at": "iso",
    "months": [{"month": "str", "days": "num", "baseline_eur": "num", "plan_eur": "num", "saving_eur": "num",
                "days_worse": "num"}],
    "totals": {"baseline_eur": "num", "plan_eur": "num", "saving_eur": "num", "energy_saving_eur": "num",
               "capacity_charge_saving_eur": "num", "days": "num", "days_worse": "num"},
    "worst_month": {"month": "str", "saving_eur": "num"},
    "worst_day": {"date": "str", "saving_eur": "num"},
    "kpis": {"*": "num"},
    "prices_source": "str",
    "caveats?": [{"key": "str", "de": "str", "en": "str"}],
    "skipped_days?": ["any"],
    "sources?": {"*": "str"},
    "totals_detail?": {"*": "any"},
    "runtime_seconds?": ("num", None),
}
BACKTEST_JOB = {"id": "str", "status": "=queued|running|done|error", "progress": "num",
                "result?": (BACKTEST_RESULT, None), "error?": (ERROR_BODY, None), "created_at?": "iso",
                "start?": "date", "end?": "date", "file?": "str"}
LOAD_UPLOAD_RESPONSE = {
    "summary": {"rows": "num", "start": "iso", "end": "iso", "step_minutes": "num", "mean_kw": "num", "peak_kw": "num",
                "energy_mwh": "num", "column_used": "str", "unit_detected": "=kW|kWh", "input_unit?": "str",
                "peak_at?": "iso", "annual_mwh?": "num", "days_covered?": "num", "gap_steps?": "num",
                "filled_steps?": "num", "gaps?": ["any"], "warnings?": ["str"], "warnings_de?": ["str"], "backtest_start?": "date",
                "backtest_end?": "date"},
    "backtest_id": "str",
}
CALIBRATION = {
    "period_start": "str", "period_end": "str", "n_hours": "num", "coverage_p10_p90": "num",
    "target_coverage": "num", "mae_p50_eur_mwh": {"*": "num"}, "mae_baseline_last_week_eur_mwh": NUM_OR_NULL,  # null while the log is shorter
    "mae_baseline_yesterday_eur_mwh": NUM_OR_NULL,  # than a week / a day
    "pr_auc_negative": {"*": "num"},
    "negative_bins": [{"from": "num", "to": "num", "predicted": "num", "observed": "num", "n": "num"}],
    "recent": {"t": ["iso"], "p50": [NUM_OR_NULL], "p10": [NUM_OR_NULL], "p90": [NUM_OR_NULL],
               "actual": [NUM_OR_NULL]},
    "by_lead?": [{"*": "any"}],
    "forecasts_logged?": "num",
}
TRUST_RESPONSE = {
    "generated_at": "iso",
    "freshness": [{"key": "str", "source": "str", "fetched_at": ("iso", None), "covers_until": ("iso", None),
                   "status": "=ok|stale|missing"}],
    "calibration": (CALIBRATION, None),
    "backtests": [{"sample_id": "str", "label_de": "str", "label_en": "str", "role": "=consumer|chp", "start": "str",
                   "end": "str", "saving_eur": "num", "saving_pct": ("num", None), "saving_ct_kwh?": ("num", None), "days": "num", "days_worse": "num"}],
    "method_notes": ["str"],
    "method_notes_de?": ["str"],
    "licenses?": [{"source": "str", "license": "str"}],
    "rules_as_of?": "str",
}

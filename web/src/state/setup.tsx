/**
 * The user's site setup per role, kept in localStorage (one per browser and role), with JSON export/import.
 */
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import type { CHPSite, ConsumerSite, Role, SampleEntry, Site } from "../api/types";
import { CITIES, type City } from "../lib/setup/common";
import { DEFAULT_DEADLINE, type ChpForm } from "../lib/setup/chp";
import type { ConsumerForm } from "../lib/setup/consumer";
import { readJson, removeStorage, writeStorage } from "../lib/storage";

interface Common {
  sampleId: string | null;
  city: City;
  savedAt: string;
}
export type ConsumerSetup = Common & { role: "consumer"; site: ConsumerSite; form: ConsumerForm | null };
export type ChpSetup = Common & { role: "chp"; site: CHPSite; form: ChpForm | null; deadline: string };
export type SavedSetup = ConsumerSetup | ChpSetup;

const key = (role: Role) => `npe.setup.${role}`;
export const FILE_APP = "neg-price-engine";
const FILE_VERSION = 1;

const STATE_CITY: Record<string, City> = {
  BW: "Stuttgart", BY: "Nürnberg", BE: "Berlin", BB: "Berlin", HB: "Hamburg", HH: "Hamburg", HE: "Frankfurt",
  MV: "Hamburg", NI: "Hamburg", NW: "Köln", RP: "Frankfurt", SL: "Frankfurt", SN: "Leipzig", ST: "Leipzig",
  SH: "Hamburg", TH: "Leipzig",
};

export function cityForState(state: string | null): City {
  return (state && STATE_CITY[state]) || "Nürnberg";
}

const isCity = (c: unknown): c is City => typeof c === "string" && (CITIES as readonly string[]).includes(c);

function isSite(x: unknown, role: Role): x is Site {
  if (typeof x !== "object" || x === null) return false;
  const s = x as Partial<Site>;
  if (s.role !== role || typeof s.name !== "string") return false;
  return role === "consumer" ? Array.isArray((s as Partial<ConsumerSite>).assets) : typeof (s as Partial<CHPSite>).chp === "object";
}

/** Setup from a sample of /api/samples. */
export function setupFromSample(id: string, entry: SampleEntry, now: Date = new Date()): SavedSetup {
  const city = cityForState(entry.site.state);
  const savedAt = now.toISOString();
  return entry.site.role === "consumer"
    ? { role: "consumer", site: entry.site, form: null, sampleId: id, city, savedAt }
    : { role: "chp", site: entry.site, form: null, sampleId: id, city, deadline: DEFAULT_DEADLINE, savedAt };
}

/** The JSON file a user downloads with "save to file". */
export function exportSetup(setup: SavedSetup): string {
  return JSON.stringify({ app: FILE_APP, version: FILE_VERSION, ...setup }, null, 2);
}

/**
 * Parse an exported file (or a bare engine site JSON) for the given role. Returns null if it does not fit.
 * The form part is kept only when it comes from this app's own export.
 */
export function parseSetupFile(text: string, role: Role, now: Date = new Date()): SavedSetup | null {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof data !== "object" || data === null) return null;
  const obj = data as Record<string, unknown>;
  const own = obj.app === FILE_APP;
  const site = own ? obj.site : obj;
  if (!isSite(site, role)) return null;
  const city = isCity(obj.city) ? obj.city : cityForState(site.state ?? null);
  const form = own && typeof obj.form === "object" ? obj.form : null;
  const savedAt = now.toISOString();
  if (site.role === "consumer") {
    return { role: "consumer", site, form: form as ConsumerForm | null, sampleId: null, city, savedAt };
  }
  const deadline = typeof obj.deadline === "string" && /^\d{2}:\d{2}$/.test(obj.deadline) ? obj.deadline : DEFAULT_DEADLINE;
  return { role: "chp", site, form: form as ChpForm | null, sampleId: null, city, deadline, savedAt };
}

export function loadSetup(role: Role): SavedSetup | null {
  const s = readJson<SavedSetup>(key(role));
  return s && s.role === role && isSite(s.site, role) ? s : null;
}

interface SetupStore {
  get: (role: Role) => SavedSetup | null;
  save: (setup: SavedSetup) => void;
  clear: (role: Role) => void;
}

const SetupContext = createContext<SetupStore | null>(null);

export function SetupProvider({ children }: { children: ReactNode }) {
  const [setups, setSetups] = useState<Record<Role, SavedSetup | null>>(() => ({
    consumer: loadSetup("consumer"),
    chp: loadSetup("chp"),
  }));
  const save = useCallback((setup: SavedSetup) => {
    writeStorage(key(setup.role), JSON.stringify(setup));
    setSetups((s) => ({ ...s, [setup.role]: setup }));
  }, []);
  const clear = useCallback((role: Role) => {
    removeStorage(key(role));
    setSetups((s) => ({ ...s, [role]: null }));
  }, []);
  const value = useMemo<SetupStore>(() => ({ get: (role) => setups[role], save, clear }), [setups, save, clear]);
  return <SetupContext.Provider value={value}>{children}</SetupContext.Provider>;
}

export function useSetupStore(): SetupStore {
  const ctx = useContext(SetupContext);
  if (!ctx) throw new Error("useSetupStore must be used inside <SetupProvider>");
  return ctx;
}

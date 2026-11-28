import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { formatters, type Formatters, type Lang } from "../lib/format";
import { readStorage, writeStorage } from "../lib/storage";
import { de, type Dict } from "./de";
import { en } from "./en";

export const DICTS: Record<Lang, Dict> = { de, en };
const KEY = "npe.lang";

export interface I18n {
  lang: Lang;
  t: Dict;
  f: Formatters;
  setLang: (lang: Lang) => void;
}

const I18nContext = createContext<I18n | null>(null);

function initialLang(): Lang {
  return readStorage(KEY) === "en" ? "en" : "de";
}

export function I18nProvider({ children, lang: fixed }: { children: ReactNode; lang?: Lang }) {
  const [lang, setLangState] = useState<Lang>(() => fixed ?? initialLang());
  const setLang = useCallback((next: Lang) => {
    setLangState(next);
    writeStorage(KEY, next);
  }, []);
  useEffect(() => {
    document.documentElement.lang = lang;
  }, [lang]);
  const value = useMemo<I18n>(() => ({ lang, t: DICTS[lang], f: formatters(lang), setLang }), [lang, setLang]);
  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18n {
  const ctx = useContext(I18nContext);
  if (!ctx) throw new Error("useI18n must be used inside <I18nProvider>");
  return ctx;
}

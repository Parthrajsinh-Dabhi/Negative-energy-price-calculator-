/** Test helpers: render with router, language and setup store; demo (mock) mode on/off. */
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router";
import { I18nProvider } from "../i18n";
import type { Lang } from "../lib/format";
import { resetMockModeForTests } from "../lib/mode";
import { SetupProvider } from "../state/setup";

export function renderApp(ui: ReactElement, { route = "/", lang = "de" as Lang } = {}) {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <I18nProvider lang={lang}>
        <SetupProvider>{ui}</SetupProvider>
      </I18nProvider>
    </MemoryRouter>,
  );
}

/** Demo mode: the API answers from src/fixtures. */
export function setMock(on = true): void {
  resetMockModeForTests(on);
}

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { App } from "./App";
import { I18nProvider } from "./i18n";
import { SetupProvider } from "./state/setup";
import "./index.css";

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <BrowserRouter>
        <I18nProvider>
          <SetupProvider>
            <App />
          </SetupProvider>
        </I18nProvider>
      </BrowserRouter>
    </StrictMode>,
  );
}

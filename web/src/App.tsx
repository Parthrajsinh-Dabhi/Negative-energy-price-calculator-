/**
 * Routes. Start is the only shared screen; every other screen lives under its role's own path
 * (/energie/... for energy managers, /bhkw/... for CHP operators) with that role's own navigation.
 */
import { Suspense, lazy, useEffect } from "react";
import { Link, Navigate, Route, Routes, useLocation, useParams } from "react-router";
import type { Role } from "./api/types";
import { Layout } from "./components/Layout";
import { Card, Spinner } from "./components/ui";
import { useI18n } from "./i18n";
import { SCREENS, SCREEN_PATH, rolePath, roleFromSlug, type Screen } from "./lib/roles";
import { Start } from "./pages/Start";
import { useSetupStore } from "./state/setup";

// role screens load on demand (they carry the chart library); Start stays in the main bundle
const Tomorrow = lazy(() => import("./pages/Tomorrow").then((m) => ({ default: m.Tomorrow })));
const Week = lazy(() => import("./pages/Week").then((m) => ({ default: m.Week })));
const Savings = lazy(() => import("./pages/Savings").then((m) => ({ default: m.Savings })));
const Trust = lazy(() => import("./pages/Trust").then((m) => ({ default: m.Trust })));
const Setup = lazy(() => import("./pages/Setup").then((m) => ({ default: m.Setup })));

function ScreenFallback() {
  const { t } = useI18n();
  return (
    <p role="status" className="flex items-center gap-2 text-ink-muted">
      <Spinner className="h-4 w-4" />
      {t.common.loading}
    </p>
  );
}

function screenFromPath(path: string | undefined): Screen | null {
  return SCREENS.find((s) => SCREEN_PATH[s] === path) ?? null;
}

function ScrollToTop() {
  const { pathname } = useLocation();
  useEffect(() => {
    try {
      window.scrollTo(0, 0);
    } catch {
      // jsdom
    }
  }, [pathname]);
  return null;
}

export function NotFound() {
  const { t } = useI18n();
  return (
    <Layout>
      <Card>
        <p className="text-lg text-ink">{t.common.notFound}</p>
        <Link to="/" className="mt-4 inline-block font-semibold text-accent underline underline-offset-2">
          {t.common.toStart}
        </Link>
      </Card>
    </Layout>
  );
}

function RoleScreen({ role, screen }: { role: Role; screen: Screen }) {
  switch (screen) {
    case "tomorrow":
      return <Tomorrow role={role} />;
    case "week":
      return <Week role={role} />;
    case "savings":
      return <Savings role={role} />;
    case "trust":
      return <Trust role={role} />;
    case "setup":
      return <Setup role={role} />;
  }
}

function RoleRoute() {
  const params = useParams();
  const role = roleFromSlug(params.role);
  const screen = screenFromPath(params.screen);
  if (!role || !screen) return <NotFound />;
  return (
    <Layout role={role}>
      <Suspense fallback={<ScreenFallback />}>
        <RoleScreen role={role} screen={screen} />
      </Suspense>
    </Layout>
  );
}

/** /energie or /bhkw alone: the plan if a site is saved, otherwise the setup. */
function RoleHome() {
  const params = useParams();
  const role = roleFromSlug(params.role);
  const store = useSetupStore();
  if (!role) return <NotFound />;
  return <Navigate to={rolePath(role, store.get(role) ? "tomorrow" : "setup")} replace />;
}

export function App() {
  return (
    <>
      <ScrollToTop />
      <Routes>
        <Route path="/" element={<Start />} />
        <Route path="/:role" element={<RoleHome />} />
        <Route path="/:role/:screen" element={<RoleRoute />} />
        <Route path="*" element={<NotFound />} />
      </Routes>
    </>
  );
}

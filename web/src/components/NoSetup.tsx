/** Shown on role screens before a site is set up: set up now, or start with a sample. */
import { Link } from "react-router";
import type { Role } from "../api/types";
import { useI18n } from "../i18n";
import { SAMPLE_IDS, rolePath } from "../lib/roles";
import { useSampleLoader } from "../state/useSampleLoader";
import { Button, Card, ErrorBox, Spinner } from "./ui";

export function NoSetup({ role, text }: { role: Role; text?: string }) {
  const { t } = useI18n();
  const { load, loadingId, error } = useSampleLoader();
  return (
    <div className="space-y-4">
      <Card>
        <h1 className="text-xl font-semibold text-ink">{t.tomorrow.noSetupTitle}</h1>
        <p className="mt-2 max-w-2xl text-ink-soft">{text ?? t.tomorrow.noSetupText}</p>
        <div className="mt-5 flex flex-wrap gap-2">
          <Link
            to={rolePath(role, "setup")}
            className="inline-flex min-h-[2.5rem] items-center rounded-lg bg-accent px-4 text-sm font-semibold text-white hover:bg-accent-strong"
          >
            {t.tomorrow.setupNow}
          </Link>
          {SAMPLE_IDS[role].map((id) => (
            <Button key={id} disabled={loadingId !== null} onClick={() => void load(id)}>
              {loadingId === id && <Spinner className="h-4 w-4" />}
              {t.tomorrow.useExample(t.samples[id] ?? id)}
            </Button>
          ))}
        </div>
      </Card>
      {error && <ErrorBox error={error} />}
    </div>
  );
}

/** Einrichtung / Setup: the role's own wizard. Templates come from /api/samples, dated references from /api/references. */
import { api } from "../api/client";
import type { Role } from "../api/types";
import { ChpWizard } from "../components/setup/ChpWizard";
import { ConsumerWizard } from "../components/setup/ConsumerWizard";
import { useApi } from "../lib/useApi";

export function Setup({ role }: { role: Role }) {
  const samples = useApi("samples", (signal) => api.samples({ signal }));
  const refs = useApi(role === "chp" ? "references" : null, (signal) => api.references({ signal }));
  // the wizard works without samples or references (no templates, built-in typical values)
  return role === "consumer" ? (
    <ConsumerWizard samples={samples.data} />
  ) : (
    <ChpWizard samples={samples.data} refs={refs.data} />
  );
}

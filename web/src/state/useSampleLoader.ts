import { useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../api/client";
import type { ApiErrorBody } from "../api/types";
import { rolePath } from "../lib/roles";
import { toErrorBody } from "../lib/useApi";
import { setupFromSample, useSetupStore } from "./setup";

/** Load a sample site from /api/samples, save it as the role's setup and open its Tomorrow screen. */
export function useSampleLoader() {
  const store = useSetupStore();
  const navigate = useNavigate();
  const [loadingId, setLoadingId] = useState<string | null>(null);
  const [error, setError] = useState<ApiErrorBody | null>(null);

  async function load(id: string) {
    setLoadingId(id);
    setError(null);
    try {
      const entry = (await api.samples())[id];
      if (!entry) throw new Error(`unknown sample ${id}`);
      const setup = setupFromSample(id, entry);
      store.save(setup);
      navigate(rolePath(setup.role, "tomorrow"));
    } catch (e) {
      setError(toErrorBody(e));
    } finally {
      setLoadingId(null);
    }
  }

  return { load, loadingId, error };
}

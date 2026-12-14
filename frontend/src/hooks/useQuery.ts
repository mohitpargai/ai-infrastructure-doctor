import { useCallback, useEffect, useRef, useState } from "react";

import { apiRequest, errorMessage } from "../api/client";

interface QueryOptions {
  pollMs?: number;
  enabled?: boolean;
}

interface QueryResult<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  refresh: () => void;
  setData: (value: T | null) => void;
}

export function useQuery<T>(path: string | null, options: QueryOptions = {}): QueryResult<T> {
  const { pollMs = 0, enabled = true } = options;
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(Boolean(path && enabled));
  const [reloadKey, setReloadKey] = useState(0);
  const dataRef = useRef<T | null>(null);
  dataRef.current = data;

  const refresh = useCallback(() => {
    setReloadKey((value) => value + 1);
  }, []);

  useEffect(() => {
    if (!path || !enabled) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    let timer: number | undefined;

    const run = async () => {
      if (dataRef.current === null) {
        setLoading(true);
      }
      try {
        const payload = await apiRequest<T>(path);
        if (!cancelled) {
          setData(payload);
          setError(null);
        }
      } catch (exc) {
        if (!cancelled) {
          setError(errorMessage(exc));
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
          if (pollMs > 0) {
            timer = window.setTimeout(run, pollMs);
          }
        }
      }
    };

    void run();
    return () => {
      cancelled = true;
      if (timer) {
        window.clearTimeout(timer);
      }
    };
  }, [path, enabled, pollMs, reloadKey]);

  return { data, error, loading, refresh, setData };
}

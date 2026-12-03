import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, type Meta, request } from './http';

import { useOrganizationTiming, type OrganizationStage } from './useOrganizationTiming';

export function useResource<T>(path: string | null, retainOnReload = false, stage?: OrganizationStage) {
  const received = useOrganizationTiming(stage);
  const previousPath = useRef<string | null>(null);
  const [data, setData] = useState<T | null>(null);
  const [meta, setMeta] = useState<Meta>({});
  const [error, setError] = useState<ApiError | null>(null);
  const [loading, setLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const reload = useCallback(() => setRevision(value => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    let current = true;
    if (!retainOnReload || previousPath.current !== path) {
      setData(null);
      setMeta({});
    }
    previousPath.current = path;
    setError(null);
    setLoading(Boolean(path));
    if (path) {
      const started = performance.now();
      request<T>(path, { signal: controller.signal })
        .then(response => { if (current) { received(started); setData(response.data); setMeta(response.meta); } })
        .catch(reason => {
          if (current && reason?.name !== 'AbortError') setError(reason instanceof ApiError ? reason : new ApiError(0, 'REQUEST_FAILED', '读取失败，请重试'));
        })
        .finally(() => { if (current) setLoading(false); });
    }
    return () => { current = false; controller.abort(); };
  }, [path, revision, retainOnReload, received]);

  if (previousPath.current !== path) {
    return { data: null, meta: {} as Meta, error: null, loading: Boolean(path), reload };
  }
  return { data, meta, error, loading, reload };
}

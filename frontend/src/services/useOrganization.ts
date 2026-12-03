import { useCallback, useEffect, useRef, useState } from 'react';
import type { Department, Employee } from '../domain';
import { ApiError, type Meta, query, request } from './http';

import { useOrganizationTiming } from './useOrganizationTiming';

export function sameDataset(a: Meta, b: Meta) {
  return a.dataset_epoch === b.dataset_epoch && a.data_version === b.data_version;
}
export function datasetQuery(meta: Meta) {
  return { dataset_epoch: meta.dataset_epoch, data_version: meta.data_version };
}
const asError = (error: unknown) => error instanceof ApiError ? error : new ApiError(0, 'REQUEST_FAILED', '读取失败，请重试');
interface Branch { loaded?: boolean; loading?: boolean; cursor?: string | null; error?: ApiError | null }

export function useOrganizationTree(includeInactive: boolean) {
  const received = useOrganizationTiming('tree');
  const [nodes, setNodes] = useState<Department[]>([]);
  const [meta, setMeta] = useState<Meta>({});
  const [branches, setBranches] = useState<Record<string, Branch>>({});
  const [revision, setRevision] = useState(0);
  const generation = useRef(0);
  const current = useRef({ meta, branches, includeInactive });
  current.current = { meta, branches, includeInactive };
  const pending = useRef(new Set<string>());
  const reload = useCallback(() => setRevision(value => value + 1), []);
  const load = useCallback(async (parentId: string, append = false) => {
    const stamp = generation.current;
    const context = current.current;
    if (pending.current.has(parentId)) return;
    pending.current.add(parentId);
    setBranches(value => ({ ...value, [parentId]: { ...value[parentId], loading: true, error: null } }));
    try {
      const started = performance.now();
      const result = await request<Department[]>('/admin/api/organization/departments' + query({
        parent_id: parentId, include_inactive: context.includeInactive, limit: 100,
        ...datasetQuery(context.meta), cursor: append ? context.branches[parentId]?.cursor : undefined,
      }));
      if (stamp !== generation.current) return;
      if (context.meta.dataset_epoch && !sameDataset(context.meta, result.meta)) throw new ApiError(409, 'DATASET_CHANGED', '数据已变化，请重新读取');
      if (parentId === '0' && !append) received(started);
      setMeta(result.meta);
      setNodes(value => {
        const incoming = new Set(result.data.map(item => item.id));
        return [...value.filter(item => !incoming.has(item.id) && (append || (item.parent_id ?? '0') !== parentId)), ...result.data];
      });
      setBranches(value => ({ ...value, [parentId]: { loaded: true, loading: false, cursor: result.meta.next_cursor, error: null } }));
    } catch (error) {
      if (stamp === generation.current) setBranches(value => ({ ...value, [parentId]: { ...value[parentId], loading: false, error: asError(error) } }));
    } finally {
      if (stamp === generation.current) pending.current.delete(parentId);
    }
  }, [received]);
  useEffect(() => {
    generation.current += 1;
    pending.current.clear();
    setNodes([]); setMeta({}); setBranches({});
    current.current = { meta: {}, branches: {}, includeInactive };
    void load('0');
    return () => { generation.current += 1; };
  }, [includeInactive, revision, load]);
  return { nodes, meta, branches, load, reload, ready: Boolean(meta.dataset_epoch && meta.data_version !== undefined) };
}

export function useOrganizationPeople(departmentId: string | undefined, descendants: boolean, keyword: string, accountStatus: string, meta: Meta, viewStatus = 'none') {
  const received = useOrganizationTiming('people');
  const [data, setData] = useState<Employee[]>([]);
  const [total, setTotal] = useState<number>();
  const [readPath, setReadPath] = useState<string | null>(null);
  const [accountCounts, setAccountCounts] = useState<Record<string, number>>({});
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [revision, setRevision] = useState(0);
  const generation = useRef(0);
  const pending = useRef(false);
  const seenCursors = useRef(new Set<string>());
  const path = departmentId && meta.dataset_epoch && meta.data_version !== undefined
    ? '/admin/api/organization/employees' + query({ department_id: departmentId, include_descendants: descendants,
      keyword: keyword.trim(), account_status: accountStatus, view_status: viewStatus, limit: 20, ...datasetQuery(meta) }) : null;
  const context = useRef({ path, meta });
  context.current = { path, meta };
  const failedRead = useRef<{ cursor?: string | null; refreshCount?: number }>({});
  const read = useCallback(async (next?: string | null, refreshCount?: number) => {
    const stamp = generation.current;
    const active = context.current;
    if (!active.path || pending.current) return;
    pending.current = true;
    setLoading(true); setError(null);
    try {
      const started = performance.now();
      const known = refreshCount == null ? new Set(seenCursors.current) : new Set<string>();
      const records = new Map<string, Employee>();
      let nextCursor = next;
      let resultMeta: Meta;
      do {
        const result = await request<Employee[]>(active.path + (nextCursor ? '&cursor=' + encodeURIComponent(nextCursor) : ''));
        if (stamp !== generation.current) return;
        if (!sameDataset(active.meta, result.meta)) throw new ApiError(409, 'DATASET_CHANGED', '数据版本已变化');
        resultMeta = result.meta;
        nextCursor = result.meta.next_cursor ?? null;
        if (nextCursor && known.has(nextCursor)) throw new ApiError(200, 'INVALID_CURSOR', '分页标记重复，请重新读取');
        if (nextCursor) known.add(nextCursor);
        for (const row of result.data) records.set(row.id, row);
      } while (nextCursor && refreshCount != null && records.size < refreshCount);
      if (!next && refreshCount == null) received(started);
      seenCursors.current = known;
      setData(previous => next ? [...new Map([...previous.map(row => [row.id, row] as const), ...records]).values()] : [...records.values()]);
      setTotal(Number(resultMeta.total_count ?? 0));
      setAccountCounts((resultMeta.account_status_counts as Record<string, number>) ?? {});
      setCursor(nextCursor);
    } catch (reason) {
      if (stamp === generation.current) {
        failedRead.current = { cursor: next, refreshCount };
        setError(asError(reason));
      }
    } finally {
      if (stamp === generation.current) { pending.current = false; setLoading(false); }
    }
  }, [received]);
  useEffect(() => {
    generation.current += 1; pending.current = false; seenCursors.current.clear();
    setReadPath(path); setData([]); setTotal(undefined); setAccountCounts({}); setCursor(null); setError(null); setLoading(false);
    void read();
    return () => { generation.current += 1; };
  }, [path, revision, read]);
  const current = Boolean(path && readPath === path);
  return { data: current ? data : [], total: current ? total : undefined, accountCounts: current ? accountCounts : {},
    cursor: current ? cursor : null, loading: !current || loading, error: current ? error : null, path, more: () => read(cursor),
    refresh: () => void read(null, data.length),
    retry: () => void read(failedRead.current.cursor, failedRead.current.refreshCount),
    reload: () => setRevision(value => value + 1) };
}

import { useCallback, useLayoutEffect, useRef } from 'react';

export type OrganizationStage = 'tree' | 'summary' | 'people' | 'department' | 'chat';

/** 本页最近一次成功请求的网络和 React 提交阶段，名称中不含业务标识。 */
export function useOrganizationTiming(stage?: OrganizationStage) {
  const responseTime = useRef<number | null>(null);
  useLayoutEffect(() => {
    if (stage && responseTime.current !== null) {
      measure(stage, 'render', responseTime.current);
      responseTime.current = null;
    }
  });
  return useCallback((start: number) => {
    if (stage) {
      measure(stage, 'request', start);
      responseTime.current = performance.now();
    }
  }, [stage]);
}

function measure(stage: OrganizationStage, phase: string, start: number) {
  const name = `organization.${stage}.${phase}`;
  performance.clearMeasures?.(name);
  performance.measure?.(name, { start, end: performance.now() });
}

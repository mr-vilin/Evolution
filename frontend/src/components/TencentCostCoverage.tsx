import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Modal, Space, Table, Tag } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import { ResourceState } from './ResourceState';
import { TencentCostMonthRange, type CostMonthRange } from './TencentCostMonthRange';
import { decimalValue, TencentTime, tencentTimeStyle, timeValue, useTencentSort } from './tencentPresentation';
import { costAmount, costChangeReasons, costStatuses, currentCostMonth, type Change, type CostCoverage, type CostMonth } from './tencentCostDashboard';
import { TencentCostCalendar } from './TencentCostCalendar';
import type { CostJob } from './TencentCostJobDetail';
import { query, request } from '../services/http';
import { useResource } from '../services/useResource';

function change(value: Change) {
  if (value.value === null) return <Tag title={costChangeReasons[value.reason ?? ''] ?? '暂不可比'}>-</Tag>;
  const rate = Number(value.value);
  const percent = Math.abs(rate).toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});
  return <Tag color={rate > 0 ? 'error' : rate < 0 ? 'success' : 'default'}>
    {rate > 0 ? '↑ ' : rate < 0 ? '↓ ' : ''}{percent}%
  </Tag>;
}

export function TencentCostCoverage({accountId, latestEligibleMonth, canEdit, jobsRevision, onReconcile, onDailyFill}: {
  accountId:string; latestEligibleMonth?:string; canEdit:boolean; jobsRevision:string; onReconcile:()=>void; onDailyFill:()=>void;
}) {
  const current = currentCostMonth();
  const [selection, setSelection] = useState<CostMonthRange | null>(null);
  const [availableMonths, setAvailableMonths] = useState<string[]>([]);
  const [calendar, setCalendar] = useState<string | null>(null);
  const [reconcileMonth, setReconcileMonth] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [submittedMonths, setSubmittedMonths] = useState<string[]>([]);
  const [error, setError] = useState('');
  const keys = useRef(new Map<string,string>());
  const latest = availableMonths[availableMonths.length - 1];
  const firstInLatestYear = latest && availableMonths.find(month => month.slice(0, 4) === latest.slice(0, 4));
  const range: CostMonthRange | null = selection && selection.every(month => availableMonths.includes(month.format('YYYY-MM')))
    ? selection : firstInLatestYear ? [dayjs(`${firstInLatestYear}-01`), dayjs(`${latest}-01`)] : null;
  const start = (range?.[0] ?? current.startOf('year')).format('YYYY-MM');
  const end = (range?.[1] ?? current).format('YYYY-MM');
  const base = `/admin/api/tencent/accounts/${accountId}`;
  const result = useResource<CostCoverage>(base + '/cost-dashboard' +
    query({start_month:start, end_month:end, currency:'CNY', view:'coverage'}), true);
  const reloadCoverage = result.reload;
  const coverage = result.data;
  useEffect(() => {
    if (coverage?.available_months) setAvailableMonths(coverage.available_months);
  }, [coverage]);
  const reconcilingMonths = new Set(submittedMonths);
  for (const row of coverage?.months ?? []) {
    if (row.reconciling) reconcilingMonths.add(row.month);
  }
  const pollCoverage = [...reconcilingMonths].some(month => month >= start && month <= end);
  const lastRevision = useRef(jobsRevision);
  useEffect(() => {
    if (lastRevision.current !== jobsRevision) {
      lastRevision.current = jobsRevision;
      reloadCoverage();
    }
  }, [jobsRevision, reloadCoverage]);
  useEffect(() => {
    if (!coverage?.months) return;
    const refreshedMonths = new Set(coverage.months.map(row => row.month));
    setSubmittedMonths(previous => previous.some(month => refreshedMonths.has(month))
      ? previous.filter(month => !refreshedMonths.has(month)) : previous);
  }, [coverage]);
  useEffect(() => {
    if (!pollCoverage) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') reloadCoverage();
    }, 10000);
    return () => window.clearInterval(timer);
  }, [pollCoverage, reloadCoverage]);
  const rows = range ? coverage?.months ?? [] : [];
  const sort = useTencentSort<CostMonth>({
    total: row => decimalValue(row.total), mom: row => decimalValue(row.mom.value), yoy: row => decimalValue(row.yoy.value),
    due: row => timeValue(row.due_date ? row.due_date + 'T00:00:00+08:00' : null), success: row => timeValue(row.latest_success_at),
  });
  async function reconcile(month:string) {
    if (busy || !canEdit || reconcilingMonths.has(month)) return;
    const key = keys.current.get(month) ?? crypto.randomUUID();
    keys.current.set(month, key);
    setBusy(month);
    setError('');
    try {
      const accepted = await request<CostJob>(base + '/collection-reconciliations', {
        method:'POST', body:{month, idempotency_key:key}});
      if (!accepted.data.finished_at) setSubmittedMonths(previous => [...previous, month]);
      keys.current.delete(month);
      setReconcileMonth(null);
      reloadCoverage();
      onReconcile();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '核对任务提交失败');
    } finally {
      setBusy(null);
    }
  }
  const columns: TableColumnsType<CostMonth> = [
    {key:'month', title:'账月', dataIndex:'month', fixed:'left', width:120},
    {key:'reconciliation', title:'核对状态', width:120, render:(_, row) => {
      if (!row.reconciliation_status) return '-';
      return <Tag color={row.reconciliation_status === 'reconciled' ? 'success' : 'default'}>
        {row.reconciliation_status === 'reconciled' ? '已核对' : row.reconciliation_status === 'collected' ? '已采集' : '待核对'}
      </Tag>;
    }},
    {key:'total', ...sort.column('total'), title:'费用（元）', dataIndex:'total', width:148, align:'right',
      render:value => costAmount(value, 'CNY').replace('¥', '')},
    {key:'status', title:'覆盖状态', width:280, render:(_, row) => <Space orientation="vertical" size={4}>
      <Tag color={row.status === 'complete' ? 'success' : row.status.includes('failed') ? 'error' : 'warning'}>
        {costStatuses[row.status] ?? '待复核'}
      </Tag>
      {row.source_granularity === 'day' && row.covered_through && !row.coverage_complete &&
        <span style={tencentTimeStyle}>截至 {row.covered_through}{row.missing_dates?.length ? `（缺${row.missing_dates.length}天）` : ''}</span>}
    </Space>},
    {key:'mom', ...sort.column('mom'), title:'环比', dataIndex:'mom', width:128, render:change},
    {key:'yoy', ...sort.column('yoy'), title:'同比', dataIndex:'yoy', width:128, render:change},
    {key:'due', ...sort.column('due'), title:'开放采集日', dataIndex:'due_date', width:144,
      render:value => <span style={tencentTimeStyle}>{value || '-'}</span>},
    {key:'success', ...sort.column('success'), title:'最近成功', dataIndex:'latest_success_at', width:184,
      render:value => <TencentTime value={value} />},
    {key:'actions', title:'操作', fixed:'right', width:170, render:(_,row) => <Space wrap>
      {canEdit && (busy === row.month || reconcilingMonths.has(row.month)) ? <Button type="link" size="small" disabled>核对中</Button> :
        canEdit && row.reconciliation_status === 'collected' && row.coverage_complete && latestEligibleMonth && row.month <= latestEligibleMonth &&
        <Button type="link" size="small" disabled={Boolean(busy)}
          onClick={() => {setError(''); setReconcileMonth(row.month);}}>核对</Button>}
      <Button type="link" size="small" onClick={() => setCalendar(row.month)}>查看详情</Button>
    </Space>},
  ];
  return <>
    <Card className="tencent-cost-coverage" title="账月覆盖与比较" extra={<Space wrap>
      <TencentCostMonthRange value={range} onChange={setSelection} max={current} availableMonths={availableMonths} />
      <Button icon={<ReloadOutlined />} aria-label="刷新账月覆盖" onClick={result.reload}>刷新</Button>
    </Space>}>
      {result.error && <ResourceState {...result}>{null}</ResourceState>}
      <Table<CostMonth> rowKey="month" columns={columns} dataSource={sort.rows(rows)} loading={result.loading}
        locale={{emptyText:'暂无已采集账月'}} onChange={sort.onChange} pagination={false} scroll={{x:1400}} />
    </Card>
    <Modal centered open={Boolean(reconcileMonth)} title="确认生成手工核对任务"
      okText="确定" cancelText="取消" confirmLoading={Boolean(busy)} okButtonProps={{disabled:!canEdit}}
      closable={!busy} mask={{closable:!busy}} keyboard={!busy} cancelButtonProps={{disabled:Boolean(busy)}}
      onCancel={() => {if (!busy) setReconcileMonth(null);}} onOk={() => reconcileMonth && void reconcile(reconcileMonth)}>
      <p>是否生成 {reconcileMonth} 的手工核对任务？</p>
      {error && <Alert type="error" showIcon title={error} />}
    </Modal>
    {calendar && <TencentCostCalendar key={calendar} base={base} month={calendar} canEdit={canEdit}
      onClose={() => setCalendar(null)} onFill={() => {setCalendar(null); onDailyFill();}} />}
  </>;
}

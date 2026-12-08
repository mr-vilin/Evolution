import { useState } from 'react';
import { Button, Space, Tag } from 'antd';
import { ReloadOutlined } from '@ant-design/icons';
import type { TableColumnsType } from 'antd';
import { ResourceState } from './ResourceState';
import { TencentCostTableCard } from './TencentCostTableCard';
import { TencentCostMonthRange, type CostMonthRange } from './TencentCostMonthRange';
import { decimalValue, TencentTime, tencentTimeStyle, timeValue, useTencentSort } from './tencentPresentation';
import { costChangeReasons, costStatuses, currentCostMonth, type Change, type CostDashboard, type CostMonth } from './tencentCostDashboard';
import { query } from '../services/http';
import { useResource } from '../services/useResource';

function change(value: Change) {
  return value.value === null ? <span title={costChangeReasons[value.reason ?? ''] ?? '暂不可比'}>-</span> : `${value.value}%`;
}

export function TencentCostCoverage({accountId}: {accountId:string}) {
  const current = currentCostMonth();
  const [range, setRange] = useState<CostMonthRange>(() => [current.subtract(5, 'month'), current]);
  const [start, end] = range.map(month => month.format('YYYY-MM'));
  const result = useResource<CostDashboard>(`/admin/api/tencent/accounts/${accountId}/cost-dashboard` +
    query({start_month:start, end_month:end, currency:'CNY', view:'coverage'}));
  const sort = useTencentSort<CostMonth>({
    total: row => decimalValue(row.total), mom: row => decimalValue(row.mom.value), yoy: row => decimalValue(row.yoy.value),
    due: row => timeValue(row.due_date + 'T00:00:00+08:00'), success: row => timeValue(row.latest_success_at),
  });
  const columns: TableColumnsType<CostMonth> = [
    {key:'month', title:'账月', dataIndex:'month', fixed:'left', width:120},
    {key:'reconciliation', title:'核对状态', width:120, render:(_, row) => {
      if (!row.reconciliation_status) return '-';
      return <Tag color={row.reconciliation_status === 'reconciled' ? 'success' : 'default'}>
        {row.reconciliation_status === 'reconciled' ? '已核对' : row.reconciliation_status === 'collected' ? '已采集' : '待核对'}
      </Tag>;
    }},
    {key:'total', ...sort.column('total'), title:'费用（元）', dataIndex:'total', width:180, align:'right', render:value => value ?? '-'},
    {key:'status', title:'覆盖状态', width:280, render:(_, row) => <Space orientation="vertical" size={4}>
      <Tag color={row.status === 'complete' ? 'success' : row.status.includes('failed') ? 'error' : 'warning'}>
        {costStatuses[row.status] ?? '待复核'}
      </Tag>
      {row.source_granularity === 'day' &&
        <span style={tencentTimeStyle}>原始日费用，累计至 {row.covered_through ?? '-'}，缺 {row.missing_dates?.length ?? 0} 日</span>}
    </Space>},
    {key:'mom', ...sort.column('mom'), title:'环比', dataIndex:'mom', width:128, render:change},
    {key:'yoy', ...sort.column('yoy'), title:'同比', dataIndex:'yoy', width:128, render:change},
    {key:'due', ...sort.column('due'), title:'开放采集日', dataIndex:'due_date', width:144,
      render:value => <span style={tencentTimeStyle}>{value ?? '-'}</span>},
    {key:'success', ...sort.column('success'), title:'最近成功', dataIndex:'latest_success_at', width:184,
      render:value => <TencentTime value={value} />},
  ];
  return <TencentCostTableCard<CostMonth> title="账月覆盖与比较" rowKey="month" columns={columns}
    dataSource={sort.rows(result.data?.months ?? [])} loading={result.loading} onChange={sort.onChange}
    pagination={false} scroll={{x:1284}}>
    <Space wrap style={{marginBottom:16}}>
      <TencentCostMonthRange value={range} onChange={setRange} max={current} />
      <Button icon={<ReloadOutlined />} aria-label="刷新账月覆盖" onClick={result.reload}>刷新</Button>
    </Space>
    {result.error && <ResourceState {...result}>{null}</ResourceState>}
  </TencentCostTableCard>;
}

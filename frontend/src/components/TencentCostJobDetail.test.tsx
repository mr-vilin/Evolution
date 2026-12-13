import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { App } from 'antd';
import { afterEach, expect, it, vi } from 'vitest';
import { TencentCostJobDetail, type CostJob } from './TencentCostJobDetail';

afterEach(() => vi.unstubAllGlobals());
it('详情显示关键字段及倒序执行历史，人工重跑关联原任务', async () => {
  const requests: Array<{ path: string; body: unknown }> = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, options: RequestInit) => {
    requests.push({ path, body: JSON.parse(String(options.body)) });
    return new Response(JSON.stringify({ data: { id: '8', source_job_id: '7', status: 'pending' }, meta: {} }), { status: 202 });
  }));
  const next = vi.fn();
  render(<App><TencentCostJobDetail canRerun onRerun={next} job={{ id: '7', month: '2026-10', status: 'succeeded', source_job_id: '4', executor_name: '管理员', attempts: [
    { id: 'a', attempt_no: 1, status: 'unknown', return_state: 'UNKNOWN', error_code: 'TENCENT_COST_EXECUTOR_LOST', finished_at: null,
      execution_input: { month: '2026-10', policy: { max_attempts: 3 }, upstream_params: { PeriodType: 'month' } }, execution_output: null },
    { id: 'b', attempt_no: 2, status: 'succeeded', return_state: 'VALUE', execution_input: { month: '2026-10', config_revision: 2 },
      execution_output: { status: 'committed', row_count: 2, total: '12.00000000', currency: 'CNY', request_ids: ['original-id-a', 'original-id-b'] } },
  ] }} /></App>);
  expect(screen.getByText('状态')).toBeVisible();
  expect(screen.getByText('管理员')).toBeVisible();
  expect(screen.getByText('执行结果')).toBeVisible();
  expect(screen.getByText('采集 2 条，账单金额 12.00元')).toBeVisible();
  expect(screen.queryByText('original-id-a')).toBeNull();
  expect(screen.queryByText('第 1 次')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '执行历史' }));
  await waitFor(() => expect(screen.getByText('第 1 次')).toBeVisible());
  expect(screen.getByText('第 2 次').closest('tr')?.nextElementSibling).toBe(screen.getByText('第 1 次').closest('tr'));
  expect(screen.queryByText('最大总尝试次数')).toBeNull();
  expect(screen.queryByText('主账号')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '返回详情' }));
  expect(screen.getByText('主账号')).toBeVisible();
  expect(screen.queryByText('第 1 次')).toBeNull();
  expect(screen.queryByRole('textbox')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: '人工重跑' }));
  await waitFor(() => expect(next).toHaveBeenCalledWith('8'));
  expect(requests[0].path).toBe('/admin/api/tencent/cost-jobs/7/rerun');
  expect(requests[0].body).toMatchObject({ reason: 'after_fix' });
  expect(requests[0].body).not.toHaveProperty('actor_id');
});

it('范围批次单片成功仍披露延期及未知历史，不宣称全范围完成', () => {
  render(<App><TencentCostJobDetail canRerun={false} onRerun={vi.fn()} job={{
    id:'90',kind:'batch',month:null,status:'succeeded',scope_status:'pending',earlier_history_unknown:true,
    requested_scope:{scope:'range',start_date:'2026-02-14',end_date:'2026-03-05'},
    periods:[{period_key:'2026-02',month:'2026-02',granularity:'month'}],
    deferred_periods:['2026-03-05'],children:[],
  }} /></App>);
  expect(screen.getByText('本片已完成，申请范围仍未全部覆盖')).toBeVisible();
  expect(screen.getByText('2026-02-14 至 2026-03-05（含结束日）')).toBeVisible();
  expect(screen.getByText('2026-02（完整月）')).toBeVisible();
  expect(screen.getByText('账号费用发生起点仍未知，更早历史待评估')).toBeVisible();
});

it('补采历史每个日期一行，显示最新执行结果并限制每页五行', () => {
  const started_at = '2026-12-01T00:00:00Z';
  const finished_at = '2026-12-01T00:00:01Z';
  const children: CostJob[] = Array.from({length:6}, (_, i) => ({
    id:String(i), month:'2026-11', period_key:`2026-11-0${i + 1}`, granularity:'day',
    status:i === 0 ? 'succeeded' : 'pending', attempt_count:i === 0 ? 2 : 0,
    latest_started_at:i === 0 ? started_at : null,
    latest_attempt:i === 0 ? {id:'8', attempt_no:2, status:'succeeded', started_at, finished_at,
      execution_output:{row_count:1, total:'12.00000000'}} : null,
  }));
  render(<App><TencentCostJobDetail canRerun onRerun={vi.fn()} job={{
    id:'batch', kind:'batch', task_type:'daily_fill', month:'2026-11', status:'running', children,
    attempt_count:2, first_started_at:'2026-11-30T00:00:00Z', batch_started_at:'2026-11-30T12:00:00Z',
    missing_daily_dates:['2026-11-06'], outside_known_source_window:['2026-11-06'],
  }} /></App>);
  expect(screen.queryByText(/父批次仅汇总账月结果/)).toBeNull();
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByText('2026-11-06')).toBeNull();
  expect(screen.getByText('首次执行时间').closest('.ant-descriptions-item')).toHaveTextContent('2026-11-30 08:00:00');
  expect(screen.getByText('执行时间').closest('.ant-descriptions-item')).toHaveTextContent('2026-11-30 20:00:00');
  expect(screen.getByText('执行次数').closest('.ant-descriptions-item')).toHaveTextContent('2');
  const historyButton = screen.getByRole('button', {name:'执行历史'});
  expect(screen.getAllByRole('button')).toEqual([historyButton]);
  fireEvent.click(historyButton);
  const table = within(screen.getByRole('table'));
  const dates = () => table.getAllByRole('row').slice(1).map(row => within(row).getAllByRole('cell')[0].textContent);
  expect(dates()).toEqual(children.slice(0,5).map(child => child.period_key));
  const first = within(table.getAllByRole('row')[1]).getAllByRole('cell');
  expect(first.map(cell => cell.textContent)).toEqual([
    '2026-11-01','2','执行成功','采集 1 条，账单金额 12.00元','2026-12-01 08:00:00','2026-12-01 08:00:01',
  ]);
  fireEvent.click(screen.getByTitle('2'));
  expect(dates()).toEqual(['2026-11-06']);
});

it('单日费用补采部分失败后列出仍缺的日期', () => {
  render(<App><TencentCostJobDetail canRerun onRerun={vi.fn()} job={{
    id:'batch', kind:'batch', task_type:'daily_fill', month:'2026-12', status:'partial_failed',
    finished_at:'2026-12-04T04:00:00Z', missing_daily_dates:['2026-12-01', '2026-12-03'],
  }} /></App>);
  expect(screen.getByText('仍缺日期').closest('.ant-descriptions-item')).toHaveTextContent('2026-12-01、2026-12-03');
});

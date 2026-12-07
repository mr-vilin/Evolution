import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { App, ConfigProvider } from 'antd';
import { afterEach, expect, it, onTestFinished, vi } from 'vitest';
import { TencentCostPage } from './TencentCostPage';

afterEach(() => vi.unstubAllGlobals());

it('自动采集关闭时可补采整月，设置只发送开关与对账日', async () => {
  let enabled = false;
  const writes: Array<{path:string;body:Record<string,unknown>}> = [];
  vi.stubGlobal('fetch',vi.fn(async (path:string, options:RequestInit) => {
    const body=options.body ? JSON.parse(String(options.body)) : undefined;
    if (body) writes.push({path,body});
    let data: unknown = [];
    if (path.endsWith('/accounts')) data=[{id:'1',alias:'主账号',uin:'10001',is_enabled:true}];
    if (path.endsWith('/cost-config')) {
      if (body) enabled=body.is_enabled;
      data={is_enabled:enabled,revision:2,reconcile_day:3,latest_eligible_month:'2026-11'};
    }
    if (path.includes('/cost-jobs?')) data=[{id:'2',task_type:'monthly',period_key:'2026-11',status:'pending',display_status:'waiting_daily'}];
    if (path.endsWith('/collection-months')) data=[{id:'3'}];
    return new Response(JSON.stringify({data,meta:{total:1}}));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  expect(await screen.findByText('等待每日采集结束')).toBeVisible();
  expect(screen.queryByText('重试与执行限制')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'补采历史账单'}));
  expect(await screen.findByText('将创建 1 条手工采集任务')).toBeInTheDocument();
  fireEvent.click(await screen.findByRole('button',{name:'开始补采'}));
  await waitFor(()=>expect(writes[0].body).toMatchObject({start_month:'2026-11',end_month:'2026-11'}));
  await waitFor(()=>expect(screen.getByRole('switch',{name:'自动采集'})).toBeEnabled());
  fireEvent.click(screen.getByRole('switch',{name:'自动采集'}));
  await waitFor(()=>expect(writes[1].body).toEqual({revision:2,is_enabled:true,reconcile_day:3}));
});

it('采集任务列表使用实际执行时间，详情标题旁可以复制任务 ID', async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
  Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{writeText}});
  onTestFinished(() => {
    if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
    else Reflect.deleteProperty(navigator, 'clipboard');
  });
  const job = { id: '1', task_type: 'daily', period_key: '2026-12-05', status: 'succeeded',
    scheduled_at: '2026-12-05T16:00:00Z', latest_started_at: '2026-12-05T16:01:02Z' };
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    const data = path.endsWith('/accounts') ? [{ id: '1', alias: '主账号', uin: '10001', is_enabled: true }]
      : path.includes('/cost-jobs?') ? [job] : path.endsWith('/cost-jobs/1') ? job
      : { is_enabled: true, revision: 2, reconcile_day: 3 };
    return new Response(JSON.stringify({ data, meta: { total: 1 } }));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  expect(await screen.findByText('2026-12-06 00:01:02')).toBeVisible();
  expect(screen.queryByText('2026-12-06 00:00:00')).toBeNull();
  fireEvent.click(screen.getByText('详情'));
  const detail = screen.getByText('采集任务详情').closest<HTMLElement>('[role=dialog]')!;
  const account = await within(detail).findByText('主账号（10001）');
  await waitFor(() => expect(account).toBeVisible());
  expect(within(detail).getByText('任务 ID 1')).toBeVisible();
  fireEvent.click(within(detail).getByLabelText('复制任务 ID'));
  await waitFor(() => expect(writeText).toHaveBeenCalledWith('1'));
});

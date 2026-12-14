import '@testing-library/jest-dom/vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { App, ConfigProvider, theme } from 'antd';
import { afterEach, expect, it, onTestFinished, vi } from 'vitest';
import { TencentCostCalendar } from '../components/TencentCostCalendar';
import { TencentCostCoverage } from '../components/TencentCostCoverage';
import { TencentCostPage } from './TencentCostPage';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

it('本月日历已有金额时仍可确认看板缺少的日期', async () => {
  const month = '2026-12';
  const dates = ['2026-12-01', '2026-12-03'];
  const fetchMock = vi.fn(async (_path:string, options?:RequestInit) => new Response(JSON.stringify({
    data: options?.method === 'POST' ? {id:'12'} : {
      days:dates.map(date => ({date, total:'12.00000000', future:false, average_level:'within_average'})),
      currency:'CNY', missing_dates:[], fill_gap_dates:dates, fillable_dates:dates,
      publish_billing:true, daily_average:'12.00000000', differs_from_reconciled:false,
    },
  })));
  vi.stubGlobal('fetch', fetchMock);
  const onFill = vi.fn();
  render(<ConfigProvider theme={{token:{motion:false}}}><TencentCostCalendar base="/cost" month={month}
    canEdit onClose={vi.fn()} onFill={onFill} /></ConfigProvider>);
  fireEvent.click(await screen.findByRole('button', {name:'补采单日费用'}));
  const confirmation = within(screen.getByText('确认补采单日费用').closest<HTMLElement>('[role="dialog"]')!);
  expect(confirmation.getByText('补采成功后，这些日期的费用将计入看板。')).toBeInTheDocument();
  expect(confirmation.getByText('2026-12-01、2026-12-03')).toBeInTheDocument();
  fireEvent.click(confirmation.getByRole('button', {name:'开始补采'}));
  await waitFor(() => expect(onFill).toHaveBeenCalledOnce());
  expect(fetchMock).toHaveBeenLastCalledWith('/cost/collection-daily-fills', expect.objectContaining({
    method:'POST', body:expect.stringContaining('"confirmed_dates":["2026-12-01","2026-12-03"],"expected_publish_billing":true'),
  }));
});

it('账月筛选跳转至有数据的历史范围并禁用缺口月份', async () => {
  vi.setSystemTime(new Date('2026-12-08T04:00:00Z'));
  const availableMonths = ['2022-12', '2023-03', '2023-05'];
  const months = ['2023-03', '2023-04', '2023-05'].map((month, index) => ({
    month, total:index === 1 ? null : '0.00000000', status:index === 1 ? 'failed' : 'complete',
    coverage_complete:index !== 1, mom:{value:null}, yoy:{value:null},
  }));
  const fetchMock = vi.fn(async (path:string) => new Response(JSON.stringify({data:{
    available_months:availableMonths,
    months:months.filter(row => {
      const query = new URL(path, 'http://localhost').searchParams;
      return row.month >= query.get('start_month')! && row.month <= query.get('end_month')!;
    }),
  }})));
  vi.stubGlobal('fetch', fetchMock);
  render(<ConfigProvider theme={{token:{motion:false}}}><TencentCostCoverage accountId="1" canEdit={false}
    jobsRevision="" onReconcile={vi.fn()} onDailyFill={vi.fn()} /></ConfigProvider>);
  const start = screen.getByPlaceholderText('开始月份');
  const end = screen.getByPlaceholderText('结束月份');
  await waitFor(() => expect(start).toHaveValue('2023-03'));
  expect(end).toHaveValue('2023-05');
  expect(await screen.findByText('采集失败 / 缺口')).toBeVisible();
  fireEvent.click(start);
  const cells = (month:string) => [...document.querySelectorAll(`td[title="${month}"]`)];
  await waitFor(() => expect(cells('2023-04').length).toBeGreaterThan(0));
  expect(cells('2023-04').every(cell => cell.classList.contains('ant-picker-cell-disabled'))).toBe(true);
  const selectMarch = () => fireEvent.click(cells('2023-03').find(cell => !cell.classList.contains('ant-picker-cell-disabled'))!);
  expect(cells('2023-05').some(cell => !cell.classList.contains('ant-picker-cell-disabled'))).toBe(true);
  selectMarch();
  await waitFor(() => expect(end).toHaveFocus());
  selectMarch();
  const marchRequest = expect.stringContaining('start_month=2023-03&end_month=2023-03');
  await waitFor(() => expect(fetchMock).toHaveBeenLastCalledWith(marchRequest, expect.anything()));
  const requestCount = fetchMock.mock.calls.length;
  fireEvent.click(screen.getByRole('button', {name:'刷新账月覆盖'}));
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(requestCount + 1));
  expect(fetchMock).toHaveBeenLastCalledWith(marchRequest, expect.anything());
  expect(end).toHaveValue('2023-03');
});

it('核对确认可取消，补采提交后返回任务列表', async () => {
  vi.setSystemTime(new Date('2026-12-08T04:00:00Z'));
  const submissions: Array<{path:string; month:string}> = [];
  let fillAccepted = false;
  const month = '2026-11';
  const result = {month, total:'100.00000000', status:'complete', coverage_complete:true,
    reconciliation_status:'collected', mom:{value:'10.0'}, yoy:{value:'-15.0'}};
  const days = Array.from({length:30}, (_, i) => ({date:`${month}-${String(i + 1).padStart(2, '0')}`,
    total:['100.00000000', '120.00000000', null, '0.00000000', '121.00000000'][i] ?? (i === 2 ? null : '100.00000000'),
    pending_confirmation:i === 2,
    future:false, average_level:i === 2 ? null : i === 1 ? 'within_20_percent' : i === 4 ? 'over_20_percent' : 'within_average'}));
  const missing_dates = [days[2].date];
  vi.stubGlobal('fetch', vi.fn(async (path:string, options?:RequestInit) => {
    let data: unknown;
    if (options?.method === 'POST') {
      submissions.push({path, month:JSON.parse(String(options.body)).month});
      fillAccepted = path.endsWith('/collection-daily-fills');
      data = {id:fillAccepted ? '12' : '11'};
    } else if (path.endsWith('/accounts')) data = [{id:'1', alias:'主账号', uin:'10001', is_enabled:true}];
    else if (path.endsWith('/cost-config')) data = {is_enabled:true, revision:2, reconcile_day:3, latest_eligible_month:month};
    else if (path.includes('/cost-dashboard')) data = {available_months:[month], months:[result]};
    else if (path.endsWith('/cost-calendar/' + month)) data = {days, currency:'CNY', missing_dates, fillable_dates:missing_dates,
      daily_average:'100.00000000', differs_from_reconciled:true, reconciliation_difference:'-36.50000000'};
    else if (path.includes('/cost-jobs?')) data = fillAccepted ? [{id:'12', month, task_type:'daily_fill', status:'pending'}] : [];
    return new Response(JSON.stringify({data, meta:{total:fillAccepted ? 1 : 0}}));
  }));

  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  fireEvent.click(await screen.findByText(/^核\s*对$/, {selector:'button span'}, {timeout:5000}));
  const checkPrompt = screen.getByText(`是否生成 ${month} 的手工核对任务？`);
  const check = within(checkPrompt.closest<HTMLElement>('[role="dialog"]')!);
  expect(checkPrompt).toBeInTheDocument();
  expect(submissions).toEqual([]);
  fireEvent.click(check.getByText(/取\s*消/, {selector:'button span'}));
  expect(screen.getByText(/↑ 10\.00%/)).toHaveClass('ant-tag-error');
  expect(screen.getByText(/↓ 15\.00%/)).toHaveClass('ant-tag-success');

  fireEvent.click(screen.getByText('查看详情', {selector:'button span'}));
  const calendar = await screen.findByLabelText(`${month} 单日费用日历`);
  expect(calendar.children).toHaveLength(49);
  expect([...calendar.children].slice(-6).every(cell => cell.getAttribute('aria-hidden') === 'true' && !cell.textContent)).toBe(true);
  const tokens = theme.getDesignToken();
  const cellFor = (day:string) => within(within(calendar).getByLabelText(`${month}-${day}`));
  expect(cellFor('01').getByText('¥100.00').parentElement).toHaveStyle({backgroundColor:tokens.colorSuccessBg});
  expect(cellFor('02').getByText('¥120.00').parentElement).toHaveStyle({backgroundColor:tokens.colorWarningBg});
  expect(cellFor('03').getByText('0元').parentElement).toHaveStyle({backgroundColor:tokens.colorWarningBg});
  await waitFor(() => expect(cellFor('03').getByText('单日费用待确认')).toBeVisible());
  expect(cellFor('04').getByText('¥0.00').parentElement).toHaveStyle({backgroundColor:tokens.colorSuccessBg});
  expect(cellFor('05').getByText('¥121.00').parentElement).toHaveStyle({backgroundColor:tokens.colorErrorBg});
  expect(screen.getByText('日均费用：¥100.00')).toBeInTheDocument();
  expect(screen.getByText('单日费用合计与已核对的整月金额不一致，差额 −36.50 元')).toBeInTheDocument();
  fireEvent.click(screen.getByText('补采单日费用', {selector:'button span'}));
  const fillPrompt = screen.getByText(`是否补采 ${month} 缺失的单日费用？`);
  const fill = within(fillPrompt.closest<HTMLElement>('[role="dialog"]')!);
  expect(fillPrompt).toBeInTheDocument();
  expect(submissions).toEqual([]);
  fireEvent.click(fill.getByText('开始补采', {selector:'button span'}));
  expect(await screen.findByText('等待执行')).toBeInTheDocument();
  expect(submissions).toEqual([{path:'/admin/api/tencent/accounts/1/collection-daily-fills', month}]);
  expect(screen.queryByText('采集任务详情')).toBeNull();
});

it.each([true, false])('核对提交不打开详情，状态更新后解除禁用（核对成功：%s）', async succeeded => {
  vi.setSystemTime(new Date('2026-12-08T04:00:00Z'));
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  const intervals = vi.spyOn(window, 'setInterval');
  const month = '2026-11';
  let submitted = false;
  let finished = false;
  let activeReads = 0;
  const fetchMock = vi.fn(async (path:string, options?:RequestInit) => {
    let data: unknown = [];
    if (path.endsWith('/accounts')) data = [{id:'1', alias:'主账号', uin:'10001', is_enabled:true}];
    if (path.endsWith('/cost-config')) data = {is_enabled:true, revision:2, reconcile_day:3, latest_eligible_month:month};
    if (path.endsWith('/collection-reconciliations') && options?.method === 'POST') {
      submitted = true;
      data = {id:'11', month, task_type:'reconcile', status:'pending'};
    }
    if (path.includes('/cost-dashboard')) {
      const active = submitted && !finished;
      if (active) activeReads++;
      data = {available_months:[month], months:[{month, total:'100.00000000', status:'complete', coverage_complete:true,
        reconciling:active, reconciliation_status:finished && succeeded ? 'reconciled' : 'collected',
        mom:{value:null}, yoy:{value:null}}]};
    }
    return new Response(JSON.stringify({data, meta:{total:0}}));
  });
  vi.stubGlobal('fetch', fetchMock);
  const page = render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  fireEvent.click(await screen.findByText(/^核\s*对$/, {selector:'button span'}, {timeout:5000}));
  const prompt = screen.getByText(`是否生成 ${month} 的手工核对任务？`);
  fireEvent.click(within(prompt.closest<HTMLElement>('[role="dialog"]')!).getByText(/确\s*定/, {selector:'button span'}));
  const pendingButton = await screen.findByText('核对中', {selector:'button span'});
  expect(pendingButton.closest('button')).toBeDisabled();
  expect(screen.queryByText('采集任务详情')).toBeNull();
  expect(fetchMock.mock.calls.filter(([path]) => path.endsWith('/cost-jobs/11'))).toHaveLength(0);
  await waitFor(() => expect(activeReads).toBeGreaterThan(0));

  page.unmount();
  intervals.mockClear();
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  expect((await screen.findByText('核对中', {selector:'button span'})).closest('button')).toBeDisabled();
  const refreshCoverage = intervals.mock.calls.filter(([, delay]) => delay === 10000).at(-1)?.[0];
  expect(refreshCoverage).toBeTypeOf('function');
  finished = true;
  act(() => refreshCoverage?.());
  if (succeeded) {
    expect(await screen.findByText('已核对')).toBeInTheDocument();
    expect(screen.queryByText(/^核\s*对$/, {selector:'button span'})).toBeNull();
  } else {
    expect((await screen.findByText(/^核\s*对$/, {selector:'button span'})).closest('button')).toBeEnabled();
  }
  expect(screen.queryByText('核对中')).toBeNull();
});

it('采集结果展示核对零差额、缺账差额、具体原因和空值', async () => {
  const jobs = [
    { id: '1', task_type: 'monthly', period_key: '2026-11', status: 'succeeded',
      reconciliation: { missing_days: 0, total: '120.00000000', difference: '0.00000000' } },
    { id: '2', task_type: 'daily', period_key: '2026-12-03', status: 'stopped', error_code: 'TENCENT_COLLECTION_DISABLED' },
    { id: '3', task_type: 'daily', period_key: '2026-12-04', status: 'pending' },
    { id: '4', task_type: 'monthly', period_key: '2026-10', status: 'succeeded',
      reconciliation: { missing_days: 2, total: '100.00000000', difference: null, adjustment_amount: '-0.00000001' } },
    { id: '5', task_type: 'monthly', period_key: '2026-09', status: 'succeeded',
      reconciliation: { missing_days: 0, total: '100.00000000', difference: '9007199254740992.12999999' } },
    { id: '6', task_type: 'monthly', period_key: '2026-08', status: 'succeeded',
      reconciliation: { missing_days: 3, total: '100.00000000', difference: null, adjustment_amount: '-1.99999999' } },
    { id: '7', task_type: 'daily', granularity:'day', period_key:'2026-12-05', status:'retry_wait',
      latest_attempt:{error_code:'TENCENT_COST_ZERO_UNCONFIRMED'} },
    { id: '8', task_type: 'manual', granularity:'month', period_key:'2023-04', status:'failed',
      error_code:'TENCENT_COST_TOTAL_MISMATCH' },
    { id: '9', task_type: 'manual', granularity:'month', period_key:'2023-01', status:'retry_wait',
      latest_attempt:{error_code:'TENCENT_COST_NOT_READY'} },
    { id: '10', task_type: 'manual', granularity:'month', period_key:'2023-02', status:'failed',
      error_code:'TENCENT_COST_DETAIL_MISMATCH' },
  ];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    const data = path.endsWith('/accounts') ? [{ id: '1', alias: '主账号', uin: '10001', is_enabled: true }]
      : path.includes('/cost-jobs?') ? jobs : { is_enabled: true, revision: 2, reconcile_day: 3 };
    return new Response(JSON.stringify({ data, meta: { total: jobs.length } }));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  expect(await screen.findByText('核对成功，差额0.00元', {}, {timeout:5000})).toBeVisible();
  expect(screen.getByText('缺账2天，核对差额0.00元')).toBeVisible();
  expect(screen.getByText('核对成功，差额9007199254740992.12元')).toBeVisible();
  expect(screen.getByText('缺账3天，核对差额-1.99元')).toBeVisible();
  expect(screen.getByText('自动采集已关闭')).toBeVisible();
  expect(screen.getByText('单日费用待确认')).toBeVisible();
  expect(screen.getByText('账单金额不一致')).toBeVisible();
  expect(screen.getByText('账单明细不一致')).toBeVisible();
  expect(screen.getByText('腾讯云账单尚未就绪')).toBeVisible();
  const pendingRow = screen.getByText('2026-12-04').closest('tr');
  expect(pendingRow?.cells[3]).toHaveTextContent(/^\-$/);
});

it('列表可直接重试，受理结果未知时详情用同一请求标识重试', async () => {
  const failed = {id:'649', month:'2026-12', task_type:'manual', period_key:'2026-12-13',
    status:'failed', display_status:'abnormal', granularity:'day', error_code:'TENCENT_COST_ZERO_UNCONFIRMED'};
  const retried = {id:'650', month:'2026-12', task_type:'manual', period_key:'2026-12-13', status:'pending'};
  const posts: Array<{idempotency_key:string; reason:string}> = [];
  vi.stubGlobal('fetch', vi.fn(async (path:string, options?:RequestInit) => {
    if (path.endsWith('/cost-jobs/649/rerun')) {
      expect(options?.method).toBe('POST');
      posts.push(JSON.parse(String(options?.body)));
      if (posts.length === 1) throw new TypeError('response lost');
      return new Response(JSON.stringify({data:retried, meta:{}}), {status:202});
    }
    let data: unknown = [];
    if (path.endsWith('/accounts')) data = [{id:'1', alias:'主账号', uin:'10001', is_enabled:true}];
    if (path.endsWith('/cost-config')) data = {is_enabled:true, revision:2, reconcile_day:3};
    if (path.includes('/cost-jobs?')) data = posts.length === 2 ? [retried, failed] : [failed];
    if (path.endsWith('/cost-jobs/649')) data = failed;
    if (path.endsWith('/cost-jobs/650')) data = retried;
    return new Response(JSON.stringify({data, meta:{total:Array.isArray(data) ? data.length : 0}}));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  const row = within((await screen.findByText('执行异常')).closest('tr')!);
  const rowDetails = row.getByText('详情').closest('button')!;
  const rowRetry = row.getByText('重试').closest('button')!;
  expect(rowDetails.compareDocumentPosition(rowRetry) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await act(async ()=>{fireEvent.click(rowRetry);});
  expect(posts).toHaveLength(1);
  expect(screen.queryByText('采集任务详情')).toBeNull();

  fireEvent.click(rowDetails);
  const dialog = within((await screen.findByText('采集任务详情')).closest<HTMLElement>('[role="dialog"]')!);
  const retry = await dialog.findByText('重试');
  expect(dialog.queryByText('重跑原因')).toBeNull();
  await act(async ()=>{fireEvent.click(retry);});
  expect(await dialog.findByText('等待执行')).toBeInTheDocument();
  expect(posts).toEqual([
    {idempotency_key:expect.any(String), reason:'refresh_result'},
    {idempotency_key:posts[0].idempotency_key, reason:'refresh_result'},
  ]);
});

it('采集任务列表每十秒刷新，打开的任务详情只查询一次', async () => {
  const intervals = vi.spyOn(window, 'setInterval');
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  let jobReads = 0;
  let detailReads = 0;
  const job = { id: '1', task_type: 'daily', period_key: '2026-12-05' };
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    let data: unknown = [];
    if (path.endsWith('/accounts')) data = [{ id: '1', alias: '主账号', uin: '10001', is_enabled: true }];
    if (path.endsWith('/cost-config')) data = { is_enabled: true, revision: 2, reconcile_day: 3 };
    if (path.includes('/cost-jobs?')) {
      jobReads += 1;
      data = [{ ...job, status: jobReads === 1 ? 'pending' : 'succeeded' }];
    }
    if (path.endsWith('/cost-jobs/1')) {
      detailReads += 1;
      data = { ...job, status: 'pending' };
    }
    return new Response(JSON.stringify({ data, meta: { total: 1 } }));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  expect(await screen.findByText('2026-12-05')).toBeVisible();
  fireEvent.click(screen.getByText('详情'));
  await waitFor(() => expect(detailReads).toBe(1));
  const refreshIntervals = intervals.mock.calls.filter(([, delay]) => delay === 10000);
  expect(refreshIntervals).toHaveLength(1);
  const [refresh] = refreshIntervals[0];
  act(() => refresh());
  expect(await screen.findByText('写入费用完成')).toBeVisible();
  expect(jobReads).toBe(2);
  act(() => refresh());
  await waitFor(() => expect(jobReads).toBe(3));
  expect(detailReads).toBe(1);
});

it.each([2, 5])('账号数量为 %i 时不显示分页', async count => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    const data = path.endsWith('/accounts') ? Array.from({ length: count }, (_, index) => ({
      id: String(index + 1), alias: `账号${index + 1}`, uin: String(10001 + index), is_enabled: true,
    })) : path.endsWith('/cost-config') ? { is_enabled: true, revision: 2, reconcile_day: 3 } : [];
    return new Response(JSON.stringify({ data, meta: { total: 0 } }));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  fireEvent.click(await screen.findByLabelText('切换账号'));
  const modal = (await screen.findByText('切换腾讯云账号')).closest('.ant-modal') as HTMLElement;
  expect(within(modal).getAllByRole('radio')).toHaveLength(count);
  expect(modal.querySelector('.ant-pagination')).toBeNull();
});

it('在数据采集标题旁切换账号并加载对应的采集设置和任务', async () => {
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    const data = path.endsWith('/accounts') ? Array.from({ length: 6 }, (_, index) => ({
      id: String(index + 1), alias: `账号${index + 1}`, uin: String(10001 + index), is_enabled: true,
    })) : path.endsWith('/cost-config') ? {
      is_enabled: path.includes('/6/'), revision: 2, reconcile_day: 3, latest_eligible_month: '2026-11',
    } : [];
    return new Response(JSON.stringify({ data, meta: { total: 0 } }));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  const header = screen.getByTestId('pro-page-header');
  expect(within(header).getByRole('heading', { name: '数据采集' })).toBeVisible();
  const switchButton = await within(header).findByLabelText('切换账号');
  expect(within(header).getByText('账号：账号1（10001）')).toBeVisible();
  fireEvent.click(switchButton);
  const modal = (await screen.findByText('切换腾讯云账号')).closest('.ant-modal') as HTMLElement;
  expect(within(modal).getAllByRole('radio')).toHaveLength(5);
  expect(within(modal).getByRole('radio', { name: '账号1（10001）' })).toBeChecked();
  fireEvent.click(within(modal).getByTitle('2'));
  expect(within(modal).getAllByRole('radio')).toHaveLength(1);
  fireEvent.click(within(modal).getByRole('radio', { name: '账号6（10006）' }));
  expect(within(header).getByText('账号：账号1（10001）')).toBeVisible();
  fireEvent.click(within(modal).getByRole('button', { name: /确\s*定/ }));
  await waitFor(() => expect(screen.getByRole('switch', { name: '自动采集' })).toBeChecked());
  expect(within(header).getByText('账号：账号6（10006）')).toBeVisible();
  expect(paths).toContain('/admin/api/tencent/accounts/6/cost-config');
  expect(paths.some(path => path.startsWith('/admin/api/tencent/accounts/6/cost-jobs?'))).toBe(true);
  fireEvent.click(switchButton);
  expect(within(modal).getByRole('radio', { name: '账号6（10006）' })).toBeChecked();
  fireEvent.click(within(modal).getByTitle('1'));
  fireEvent.click(within(modal).getByRole('radio', { name: '账号1（10001）' }));
  fireEvent.click(within(modal).getByRole('button', { name: /取\s*消/ }));
  expect(within(header).getByText('账号：账号6（10006）')).toBeVisible();
});

it('自动采集关闭时可补采整月，设置只发送开关与对账日', async () => {
  let enabled = false;
  let reconcileDay = 3;
  const jobQueries: string[] = [];
  const writes: Array<{path:string;body:Record<string,unknown>}> = [];
  vi.stubGlobal('fetch',vi.fn(async (path:string, options:RequestInit) => {
    const body=options.body ? JSON.parse(String(options.body)) : undefined;
    if (body) writes.push({path,body});
    let data: unknown = [];
    if (path.endsWith('/accounts')) data=[{id:'1',alias:'主账号',uin:'10001',is_enabled:true}];
    if (path.endsWith('/cost-config')) {
      if (body) {enabled=body.is_enabled;reconcileDay=body.reconcile_day;}
      data={is_enabled:enabled,revision:2,reconcile_day:reconcileDay,latest_eligible_month:'2026-11'};
    }
    if (path.includes('/cost-jobs?')) {
      jobQueries.push(path);
      data=[{id:'2',task_type:'monthly',period_key:'2026-11',status:'pending',display_status:'waiting_daily'}];
    }
    if (path.endsWith('/collection-months')) data=[{id:'3'}];
    return new Response(JSON.stringify({data,meta:{total:1}}));
  }));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentCostPage /></App></ConfigProvider>);
  expect(await screen.findByText('等待执行')).toBeVisible();
  fireEvent.mouseDown(screen.getByRole('combobox', { name: '任务状态' }));
  const dropdown = (await screen.findByText('执行中')).closest('.ant-select-dropdown') as HTMLElement;
  expect(within(dropdown).getAllByText(/^(等待执行|执行中|执行成功|执行失败|已停止)$/)).toHaveLength(5);
  fireEvent.click(within(dropdown).getByText('等待执行'));
  await waitFor(() => expect(jobQueries.some(path => path.includes('status=waiting'))).toBe(true));
  expect(screen.queryByText('重试与执行限制')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'补采历史账单'}));
  expect(await screen.findByText('将创建 1 条手工采集任务')).toBeInTheDocument();
  fireEvent.click(await screen.findByRole('button',{name:'开始补采'}));
  await waitFor(()=>expect(writes[0].body).toMatchObject({start_month:'2026-11',end_month:'2026-11'}));
  await waitFor(()=>expect(screen.getByRole('switch',{name:'自动采集'})).toBeEnabled());
  fireEvent.click(screen.getByRole('switch',{name:'自动采集'}));
  const enabledModal = (await screen.findByText('开启自动采集')).closest('.ant-modal') as HTMLElement;
  expect(writes).toHaveLength(1);
  expect(screen.getByRole('switch',{name:'自动采集'})).not.toBeChecked();
  fireEvent.click(within(enabledModal).getByRole('button', { name: /取\s*消/ }));
  expect(writes).toHaveLength(1);
  fireEvent.click(screen.getByRole('switch',{name:'自动采集'}));
  fireEvent.click(within(enabledModal).getByRole('button', { name: /确\s*定/ }));
  await waitFor(()=>expect(writes[1].body).toEqual({revision:2,is_enabled:true,reconcile_day:3}));
  await waitFor(()=>expect(screen.getByRole('switch',{name:'自动采集'})).toBeChecked());
  fireEvent.click(screen.getByRole('switch',{name:'自动采集'}));
  const disabledModal = (await screen.findByText('关闭自动采集')).closest('.ant-modal') as HTMLElement;
  expect(writes).toHaveLength(2);
  fireEvent.click(within(disabledModal).getByRole('button', { name: /取\s*消/ }));
  fireEvent.mouseDown(screen.getByLabelText('每月对账日'));
  fireEvent.click(await screen.findByText('5 日'));
  const dayModal = (await screen.findByText('修改对账日')).closest('.ant-modal') as HTMLElement;
  expect(writes).toHaveLength(2);
  fireEvent.click(within(dayModal).getByRole('button', { name: /取\s*消/ }));
  expect(writes).toHaveLength(2);
  fireEvent.mouseDown(screen.getByLabelText('每月对账日'));
  fireEvent.click(await screen.findByText('5 日'));
  fireEvent.click(within(dayModal).getByRole('button', { name: /确\s*定/ }));
  await waitFor(()=>expect(writes[2].body).toEqual({revision:2,is_enabled:true,reconcile_day:5}));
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
  expect(within(detail).queryByText('任务 ID 1')).toBeNull();
  expect(within(detail).getByLabelText('复制任务 ID')).toBeVisible();
  fireEvent.click(within(detail).getByLabelText('复制任务 ID'));
  await waitFor(() => expect(writeText).toHaveBeenCalledWith('1'));
});

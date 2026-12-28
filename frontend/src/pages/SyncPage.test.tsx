import { App } from 'antd';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { SyncPage } from './SyncPage';
import { SyncJobPage } from './SyncJobPage';

function Address() { return <output aria-label="当前地址">{useLocation().pathname}</output>; }
afterEach(() => vi.unstubAllGlobals());
const meta = { dataset_epoch: 'e', data_version: 1, next_cursor: null };
function setup(path = '/sync') {
  render(<App><MemoryRouter initialEntries={[path]}><Address /><Routes><Route path="/sync" element={<SyncPage />} /><Route path="/sync/jobs/:id" element={<SyncJobPage />} /></Routes></MemoryRouter></App>);
}
it('任务类型右侧复制当前任务 ID，剪贴板不可用时可手动复制', async () => {
  const user = userEvent.setup();
  const job = { job_id: 'Job-Aa12', type: 'reconcile', status: 'succeeded', phase: 'published' };
  vi.stubGlobal('fetch', async (url: string) => Response.json({
    data: url.endsWith('/progress') ? job : [], meta,
  }));
  setup('/sync/jobs/' + job.job_id);
  const button = await screen.findByRole('button', { name: '复制任务 ID' });
  expect(button.closest('.ant-descriptions-item-content')?.textContent).toBe('全量校准任务');
  await user.click(button);
  expect(await navigator.clipboard.readText()).toBe(job.job_id);
  expect(await screen.findByText('已复制')).toBeTruthy();

  const write = vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValueOnce(new Error('denied'));
  try {
    await user.click(button);
    expect(await screen.findByText('复制失败，请手动复制任务 ID')).toBeTruthy();
    expect(screen.getByText(job.job_id)).toBeTruthy();
  } finally {
    write.mockRestore();
  }
});
it.each([
  ['succeeded', 0, null],
  ['succeeded', 2, '有 2 个对象待核验'],
  ['failed', 0, '飞书读取失败'],
  ['queued', 0, '等待自动重试'],
  ['running', 0, null],
] as const)('任务状态 %s、失败数 %i 时区分本次结果与历史错误', async (status, failure_count, expected) => {
  const job = { job_id: 'retry', type: 'reconcile', status, failure_count, retry_count: 1,
    error_code: 'FEISHU_UNAVAILABLE', error_detail: '飞书读取失败' };
  vi.stubGlobal('fetch', async (url: string) => Response.json({
    data: url.endsWith('/progress') ? job : [], meta,
  }));
  setup('/sync/jobs/retry');
  await screen.findByText('全量校准任务');
  if (expected) expect(screen.getByText(expected)).toBeTruthy();
  else expect(screen.queryByRole('alert')).toBeNull();
  expect(Boolean(screen.queryByText('存在异常对象，请检查处理结果'))).toBe(failure_count > 0);
  if (status === 'succeeded') expect(screen.queryByText('飞书读取失败')).toBeNull();
});
it('旧任务链接进入独立详情，默认成员并能查看新增及关系变更', async () => {
  const paths: string[] = [];
  let releaseResults!: () => void;
  const firstResults = new Promise<void>(resolve => { releaseResults = resolve; });
  vi.stubGlobal('fetch', async (url: string) => {
    paths.push(url);
    if (url === '/admin/api/sync/jobs/j1/progress') return Response.json({ data: { job_id: 'j1', type: 'full', status: 'succeeded', phase: 'published', executor_name: '执行甲', executor_avatar_url: '/executor.png', processed_count: 2, progress_total: 2, attempt: 1, result_revision: 1 }, meta });
    if (url.startsWith('/admin/api/sync/jobs/j1/results?')) {
      const params = new URLSearchParams(url.split('?')[1]);
      const objectType = params.get('object_type');
      const changeType = params.get('change_type');
      if (objectType === 'employee') await firstResults;
      const rows = objectType === 'employee' ? [
        { id: 1, object_type: 'employee', object_id: 'u', object_name: '测试成员', avatar_url: '/employee.png', status: 'succeeded', change_type: 'create', record_ids: [10], has_raw_changes: true },
      ] : changeType === 'unchanged' ? [
        { id: 2, object_type: 'department', object_id: 'd', object_name: '测试部门', status: 'succeeded', change_type: 'unchanged', has_raw_changes: false },
      ] : [];
      return Response.json({ data: rows, meta: { total: rows.length, page: 1, object_counts: { employee: 2, department: 1 }, attempt: 1, result_revision: 1, status: 'succeeded' } });
    }
    if (url === '/admin/api/sync/jobs/j1/results/raw?object_type=employee&object_id=u') return Response.json({ data: [
      { id: 10, object_type: 'employee', before: null, after: { name: '测试成员' } },
    ], meta });
    if (url === '/admin/api/organization-changes?object_type=employee&record_id=10') return Response.json({ data: [{
      id: 10, changes: [{ field: 'membership:d1', before: null, after: '主部门' },
        { field: 'join_time', label: '入职时间', before: 0, after: 1776849740 }],
      department_change: { field: 'departments', before: [], after: [{ id: 'd1', name: '运营门店', primary: true }] },
    }], meta });
    if (url === '/admin/api/status') return Response.json({ data: { initialized_at: '2026-11-01T00:00:00Z', coverage_status: 'unknown', connection: { status: 'degraded' } }, meta });
    return Response.json({ data: [], meta });
  });
  setup('/sync?job=j1');
  expect(await screen.findByAltText('执行甲的头像')).toBeTruthy();
  expect(paths.some(path => path.includes('/results?'))).toBe(true);
  expect(screen.queryByText('测试成员')).toBeNull();
  releaseResults();
  expect(await screen.findByText('测试成员')).toBeTruthy();
  expect(screen.getByLabelText('当前地址').textContent).toBe('/sync/jobs/j1');
  expect(screen.getByText('同步结果')).toBeTruthy();
  expect(screen.getByAltText('执行甲的头像').getAttribute('src')).toBe('/executor.png');
  expect(screen.getByAltText('测试成员的头像').getAttribute('src')).toBe('/employee.png');
  expect(screen.queryByText('运营门店')).toBeNull();
  fireEvent.click(document.querySelector('.ant-table-row-expand-icon-collapsed')!);
  expect(await screen.findByText('运营门店')).toBeTruthy();
  expect(screen.getByText('入职时间').closest('tr')?.textContent).toBe('入职时间-2026-04-22 17:22:20');
  expect(screen.getByText('主部门')).toBeTruthy();
  expect(screen.getByText('变更前', { selector: 'th' })).toBeTruthy();
  expect(screen.getByText('变更后', { selector: 'th' })).toBeTruthy();
  fireEvent.click(document.querySelector('.ant-table-row-expand-icon-expanded')!);
  expect(screen.queryByText('运营门店')).toBeNull();
  expect(screen.getByText('新增')).toBeTruthy();
  expect(screen.queryByText('测试部门')).toBeNull();
  expect(screen.queryByText('未变成员')).toBeNull();
  expect(screen.queryByText('刷新', { selector: 'button span' })).toBeNull();
  expect(screen.getByText('#10', { selector: 'a' }).getAttribute('href')).toBe('/logs?object_type=employee&record_id=10');
  expect(paths.some(path => path.includes('/results/raw'))).toBe(false);
  fireEvent.click(screen.getByLabelText('查看原始记录', { selector: 'button' }));
  expect(await screen.findByText('原始记录 JSON', { selector: '.ant-modal-title' })).toBeTruthy();
  expect(await screen.findByRole('table', { name: '原始 JSON 对比' })).toBeTruthy();
  fireEvent.click(document.querySelector('.ant-modal-close')!);
  const user = userEvent.setup({ pointerEventsCheck: 0 });
  await user.click(screen.getByLabelText('对象类型'));
  const departmentOption = screen.getByText('部门', { selector: '.ant-select-item-option-content span' });
  expect(departmentOption.closest('.ant-select-item-option-content')?.querySelector('.ant-badge-count')?.textContent).toBe('1');
  await user.click(departmentOption);
  await waitFor(() => expect(screen.getByLabelText('对象类型').closest('.ant-select')?.querySelector('.ant-badge-count')?.textContent).toBe('1'));
  expect(screen.queryByText('测试部门')).toBeNull();
  await user.click(screen.getByLabelText('变更类型'));
  await user.click(screen.getByText('无变化', { selector: '.ant-select-item-option-content' }));
  const departmentRow = (await screen.findByText('测试部门')).closest('tr')!;
  const recordColumn = screen.getByRole('columnheader', { name: '变更记录' }).closest('th')!;
  expect(departmentRow.cells[recordColumn.cellIndex].textContent).toBe('-');
  expect(screen.getByLabelText('查看原始记录', { selector: 'button' }).hasAttribute('disabled')).toBe(true);
});
it('列表显示业务信息及筛选，不再展示内部任务 ID 和事件面板', async () => {
  const paths: string[] = [];
  vi.stubGlobal('fetch', async (url: string) => {
    paths.push(url);
    if (url === '/admin/api/status') return Response.json({ data: { initialized_at: '2026-11-01T00:00:00Z', coverage_status: 'complete', sync_summary: { latest_job: { job_id: 'recent', status: 'succeeded' }, pending_object_count: 3 }, connection: { status: 'degraded' } }, meta });
    return Response.json({ data: [{ job_id: 'random-internal-id', type: 'full', status: 'running', phase: 'employees', trigger_label: '手动', executor_name: '测试人员', processed_count: 15, progress_total: 30, success_count: 10, started_at: '2026-11-01T03:12:34Z', finished_at: null }], meta });
  });
  setup();
  expect(await screen.findByText('测试人员')).toBeTruthy();
  const headings = Array.from(document.querySelectorAll('.ant-table-thead th')).map(cell => cell.textContent?.trim()).filter(Boolean);
  expect(headings).toEqual(['任务类型', '任务范围', '触发机制', '执行阶段', '任务状态', '进度', '执行人', '开始时间', '结束时间']);
  const jobLink = screen.getByRole('link', { name: '全量同步任务' });
  expect(jobLink.getAttribute('href')).toBe('/sync/jobs/random-internal-id');
  const cells = jobLink.closest('tr')!.cells;
  expect(cells[7].textContent).toBe('2026-11-01 11:12:34');
  expect(cells[8].textContent).toBe('-');
  fireEvent.click(screen.getByRole('columnheader', { name: /结束时间/ }));
  await waitFor(() => expect(paths.some(path => path.includes('sort_by=finished_at') && path.includes('sort=asc'))).toBe(true));
  expect(screen.getByText('50%')).toBeTruthy();
  expect(screen.getAllByLabelText('进度说明').some(element => element.closest('thead'))).toBe(true);
  expect(screen.queryByText(/random-internal-id/)).toBeNull();
  expect(screen.queryByText('同步事件')).toBeNull();
  expect(screen.queryByText('连接摘要')).toBeNull();
  expect(screen.getByLabelText('初始化日期')).toBeTruthy();
  expect(screen.queryByText('最近同步任务')).toBeNull();
  expect(screen.queryByText('飞书事件连接')).toBeNull();
  expect(screen.queryByRole('combobox', { name: '阶段' })).toBeNull();
  expect(screen.getByRole('button', { name: '全量更新' })).toBeTruthy();
  expect(screen.getByText('待核实对象')).toBeTruthy();
  expect(screen.getByText('3')).toBeTruthy();
  expect(screen.queryByText('通讯录覆盖')).toBeNull();
  const user = userEvent.setup();
  await user.click(screen.getByRole('combobox', { name: '类型' }));
  await user.click(screen.getByText('局部同步任务', { selector: '.ant-select-item-option-content' }));
  await waitFor(() => expect(paths.some(path => path.includes('type=subtree'))).toBe(true));
  expect(paths.some(path => path.includes('/sync/events'))).toBe(false);
});
it('筛选失败时回到第一页并保留有变化，刷新保留两个条件', async () => {
  const requests: URLSearchParams[] = [];
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/progress')) return Response.json({ data: { type: 'full', status: 'succeeded' }, meta });
    const params = new URLSearchParams(url.split('?')[1]);
    requests.push(params);
    const failed = params.get('status') === 'failed';
    return Response.json({ data: [{ object_type: 'employee', object_id: 'u', object_name: failed ? '失败成员' : '普通成员',
      error_code: failed ? 'FEISHU_UNAVAILABLE' : null,
      error_message: failed ? '读取飞书员工详情失败（飞书服务暂时异常，HTTP 503），共尝试 3 次。诊断编号 test123' : null,
      status: failed ? 'failed' : 'succeeded' }], meta: { page: Number(params.get('page')), total: failed ? 1 : 21 } });
  });
  setup('/sync/jobs/filter');
  const user = userEvent.setup({ pointerEventsCheck: 0 });
  await user.click(await screen.findByTitle('2'));
  await waitFor(() => expect(requests.at(-1)?.get('page')).toBe('2'));
  expect(requests.at(-1)?.get('change_type')).toBe('changed');
  await user.click(screen.getByLabelText('处理结果'));
  await user.click(screen.getByText('失败', { selector: '.ant-select-item-option-content' }));
  expect(await screen.findByText('失败成员')).toBeTruthy();
  fireEvent.focus(screen.getByLabelText('查看错误信息'));
  expect(await screen.findByText(/HTTP 503.*共尝试 3 次.*诊断编号 test123.*FEISHU_UNAVAILABLE/)).toBeTruthy();
  expect(requests.at(-1)?.get('page')).toBe('1');
  expect(requests.at(-1)?.get('change_type')).toBe('changed');
  expect(screen.getByText('有变化')).toBeTruthy();
  const count = requests.length;
  await user.click(screen.getByLabelText('刷新处理结果'));
  await waitFor(() => expect(requests.length).toBeGreaterThan(count));
  expect(requests.at(-1)?.get('status')).toBe('failed');
  expect(requests.at(-1)?.get('change_type')).toBe('changed');
});

it('切换处理结果时保留默认、手动选择和手动清空的变更类型', async () => {
  let params = new URLSearchParams();
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/progress')) return Response.json({ data: { type: 'full', status: 'succeeded' }, meta });
    params = new URLSearchParams(url.split('?')[1]);
    return Response.json({ data: [], meta: { page: 1, total: 0 } });
  });
  setup('/sync/jobs/filter');
  const user = userEvent.setup({ pointerEventsCheck: 0 });
  async function select(label: string, option: string) {
    await user.click(await screen.findByLabelText(label));
    await user.click(screen.getByText(option, { selector: '.ant-select-item-option-content' }));
  }
  await select('处理结果', '待处理');
  await waitFor(() => expect(params.get('status')).toBe('pending'));
  expect(params.get('change_type')).toBe('changed');
  await select('变更类型', '更新');
  await select('处理结果', '失败');
  await waitFor(() => expect(params.get('status')).toBe('failed'));
  expect(params.get('change_type')).toBe('update');
  await user.click(screen.getByLabelText('变更类型').closest('.ant-select')!.querySelector('.ant-select-clear')!);
  await waitFor(() => expect(params.has('change_type')).toBe(false));
  await select('处理结果', '成功');
  await waitFor(() => expect(params.get('status')).toBe('succeeded'));
  expect(params.has('change_type')).toBe(false);
  expect(screen.getByText('全部变更类型')).toBeTruthy();
});

it('同步结果可以翻到服务端第二页并在搜索时回到第一页', async () => {
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/progress')) return Response.json({ data: { type: 'full', status: 'succeeded' }, meta });
    const params = new URLSearchParams(url.split('?')[1]);
    const page = Number(params.get('page'));
    const keyword = params.get('keyword');
    const names = keyword === '目标' && page === 1 ? ['搜索命中']
      : page === 1 ? Array.from({ length: 20 }, (_, index) => `成员 ${index + 1}`) : ['成员 21'];
    return Response.json({
      data: names.map((name, index) => ({ id: (page - 1) * 20 + index + 1, object_type: 'employee',
        object_id: name, object_name: name, status: 'succeeded', change_type: 'update' })),
      meta: { total: keyword ? 1 : 21, requested_page: page, page, object_counts: { employee: 21, department: 0 } },
    });
  });
  setup('/sync/jobs/j1');
  expect(await screen.findByText('成员 20')).toBeTruthy();
  fireEvent.click(screen.getByTitle('2'));
  expect(await screen.findByText('成员 21')).toBeTruthy();
  expect(screen.queryByText('成员 20')).toBeNull();
  fireEvent.change(screen.getByPlaceholderText('搜索名称或对象 ID'), { target: { value: '目标' } });
  expect(await screen.findByText('搜索命中')).toBeTruthy();
});

it('活动详情轮询到完成后停止，保留分批入库信息', async () => {
  let progressReads = 0;
  const resultPaths: string[] = [];
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.endsWith('/progress')) {
      progressReads += 1;
      return Response.json({ data: { job_id: 'j1', type: 'reconcile', status: progressReads < 3 ? 'running' : 'succeeded', attempt: 1, result_revision: progressReads < 3 ? 1 : 2, processed_count: 50, success_count: 50 }, meta });
    }
    if (url.includes('/results?')) {
      resultPaths.push(url);
      return Response.json({ data: [], meta: { total: 0, page: 1, attempt: 1, result_revision: progressReads < 3 ? 1 : 2, status: progressReads < 3 ? 'running' : 'succeeded' } });
    }
    throw new Error('Unexpected request: ' + url);
  });
  setup('/sync/jobs/j1');
  expect(await screen.findByText('执行中')).toBeTruthy();
  expect(screen.getByText('成功 50 / 失败 0 / 已处理 50')).toBeTruthy();
  await waitFor(() => expect(progressReads).toBe(2), { timeout: 5000 });
  expect(resultPaths).toHaveLength(1);
  await waitFor(() => expect(screen.getByText('完成')).toBeTruthy(), { timeout: 5000 });
  await waitFor(() => expect(resultPaths).toHaveLength(2));
}, 12000);

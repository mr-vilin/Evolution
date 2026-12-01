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
it('旧任务链接进入独立详情，默认成员并能查看新增及关系变更', async () => {
  vi.stubGlobal('fetch', async (url: string) => {
    if (url === '/admin/api/sync/jobs/j1') return Response.json({ data: { job_id: 'j1', type: 'full', status: 'succeeded', phase: 'published', executor_name: '执行甲', executor_avatar_url: '/executor.png', processed_count: 2, progress_total: 2, details: [
      { id: 1, object_type: 'employee', object_id: 'u', object_name: '测试成员', avatar_url: '/employee.png', status: 'succeeded', action: 'create', change_type: 'create', record_ids: [10], changes: [{ id: 10, object_type: 'employee', before: null, after: { name: '测试成员' } }] },
      { id: 3, object_type: 'employee', object_id: 'other', object_name: '未变成员', status: 'succeeded', change_type: 'unchanged' },
      { id: 2, object_type: 'department', object_id: 'd', object_name: '测试部门', status: 'succeeded', action: 'unchanged', change_type: 'unchanged', changes: [] },
    ] }, meta });
    if (url === '/admin/api/organization-changes?object_type=employee&record_id=10') return Response.json({ data: [{
      id: 10, changes: [{ field: 'membership:d1', before: null, after: '主部门' }],
      department_change: { field: 'departments', before: [], after: [{ id: 'd1', name: '运营门店', primary: true }] },
    }], meta });
    if (url === '/admin/api/status') return Response.json({ data: { initialized_at: '2026-11-01T00:00:00Z', coverage_status: 'unknown', connection: { status: 'degraded' } }, meta });
    return Response.json({ data: [], meta });
  });
  setup('/sync?job=j1');
  expect(await screen.findByText('测试成员')).toBeTruthy();
  expect(screen.getByLabelText('当前地址').textContent).toBe('/sync/jobs/j1');
  expect(screen.getByText('同步结果')).toBeTruthy();
  expect(screen.getByAltText('执行甲的头像').getAttribute('src')).toBe('/executor.png');
  expect(screen.getByAltText('测试成员的头像').getAttribute('src')).toBe('/employee.png');
  expect(screen.queryByText('运营门店')).toBeNull();
  fireEvent.click(document.querySelector('.ant-table-row-expand-icon-collapsed')!);
  expect(await screen.findByText('运营门店')).toBeTruthy();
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
  fireEvent.click(screen.getByLabelText('查看原始记录', { selector: 'button' }));
  expect(await screen.findByText('原始记录 JSON', { selector: '.ant-modal-title' })).toBeTruthy();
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
it('活动详情轮询到完成后停止，保留分批入库信息', async () => {
  let reads = 0;
  vi.stubGlobal('fetch', async () => {
    reads += 1;
    return Response.json({ data: { job_id: 'j1', type: 'reconcile', status: reads === 1 ? 'running' : 'succeeded', details: [], processed_count: 50, success_count: 50 }, meta });
  });
  setup('/sync/jobs/j1');
  expect(await screen.findByText('执行中')).toBeTruthy();
  expect(screen.getByText('成功 50 / 失败 0 / 已处理 50')).toBeTruthy();
  await waitFor(() => expect(screen.getByText('完成')).toBeTruthy(), { timeout: 10000 });
});

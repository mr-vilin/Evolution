import { App } from 'antd';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import FeishuEventsPage from './FeishuEventsPage';
import FeishuEventDetailPage from './FeishuEventDetailPage';
import LogsPage from './LogsPage';

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});
afterEach(() => vi.unstubAllGlobals());

const event = {
  event_id: 'event-1', event_type: 'contact.user.updated_v3', object_id: 'u1',
  object_name: '测试员工', object_avatar_url: 'https://example.test/u1.png',
  status: 'succeeded', attempts: 1, received_at: '2026-11-28T01:00:00Z', error_code: null,
};
const payload = { header: { create_time: '1795827600000' }, event: {
  old_object: { leader_user_id: null, leaders: [], order: 0, status: { a: true, b: false }, removed: false },
  object: { leader_user_id: 'ou-one', leaders: [{ leader_type: 2, leader_id: 'ou-two' },
    { leaderType: 1, leaderID: 'ou-one' }], order: 2, status: { b: false, a: true }, added: 'after-only' },
} };
const record = {
  id: 1, object_type: 'employee', object_id: 'u1', object_name: '事件员工',
  source: 'event', event_id: event.event_id, action: 'update', actor: '系统',
  committed_at: event.received_at, changes: [{ field: 'job_title', before: '专员', after: '主管' }],
  raw_records: [{ id: 1, object_type: 'employee', before: { job_title: '专员' }, after: { job_title: '主管' } }],
};

function setup(initialPath: string, detailState?: 'empty' | 'failed') {
  const paths: string[] = [];
  vi.stubGlobal('fetch', async (url: string) => {
    paths.push(url);
    const params = new URL(url, 'http://local').searchParams;
    if (url === '/admin/api/status') return Response.json({ data: { connection: { status: 'connected' } }, meta: {} });
    if (url === '/admin/api/sync/events/event-1' && detailState === 'failed') return Response.json(
      { error: { message: '事件读取失败' } }, { status: 500 });
    if (url === '/admin/api/sync/events/event-1') return Response.json({ data: {
      ...event, event_type: 'contact.department.updated_v3', object_name: '研发部', status: 'failed',
      error_code: 'PENDING_VERIFICATION', processing: { method: 'detail' }, payload: detailState === 'empty' ? {} : payload, format_version: 2,
      field_labels: { leader_user_id: '主负责人', order: '同级部门排序', leaders: '负责人名单' },
      people: { user_id: {}, open_id: { 'ou-one': { name: '主负责人甲', avatar_url: 'https://example.test/a.png' } } },
    }, meta: {} });
    if (url.startsWith('/admin/api/sync/events?')) return Response.json({ data: [event], meta: { total_count: 1 } });
    if (params.get('object_type') === 'department') {
      return Response.json({ data: [{ ...record, id: 2, object_type: 'department', object_id: 'd1', object_name: '事件部门' }], meta: { total: 1 } });
    }
    const data = params.has('event_id') ? [record] : [record, { ...record, id: 3, event_id: null, object_name: '历史员工' }];
    return Response.json({ data, meta: { total: data.length } });
  });
  render(<App><MemoryRouter initialEntries={[initialPath]}><Routes>
    <Route path="/logs" element={<LogsPage />} />
    <Route path="/feishu-events" element={<FeishuEventsPage />} />
    <Route path="/feishu-events/:id" element={<FeishuEventDetailPage />} />
  </Routes></MemoryRouter></App>);
  return paths;
}

it('从变更记录跳转，按旧字段展示差异并查看完整载荷', async () => {
  const paths = setup('/logs');
  await screen.findByText('历史员工');
  const initialRequests = paths.length;
  fireEvent.click(screen.getByRole('button', { name: '飞书订阅事件' }));
  await screen.findByText('基本信息');
  expect(screen.getByLabelText('复制事件 ID')).toBeTruthy();
  expect(screen.getByText('研发部')).toBeTruthy();
  expect(screen.getByLabelText('复制对象 ID')).toBeTruthy();
  expect(screen.getByText('飞书详情回查')).toBeTruthy();
  expect(screen.queryByText('历史来源')).toBeNull();
  expect(screen.queryByText('关联变更记录')).toBeNull();
  expect(paths.slice(initialRequests)).toEqual(['/admin/api/sync/events/event-1']);
  const changes = within(screen.getByRole('columnheader', { name: '事件前' }).closest('table')!);
  expect(changes.queryByText('added')).toBeNull();
  expect(changes.queryByText('状态')).toBeNull();
  expect(changes.getByText('主负责人').closest('tr')?.textContent).toBe('主负责人-主负责人甲');
  expect(changes.getByText('同级部门排序').closest('tr')?.textContent).toBe('同级部门排序02');
  expect(changes.getByText('removed').closest('tr')?.textContent).toBe('removedfalse-');
  expect(changes.getByText('负责人名单').closest('tr')?.textContent).toBe('负责人名单-主负责人甲主ou-two');
  fireEvent.focus(screen.getByLabelText('查看错误编码'));
  await screen.findByText('PENDING_VERIFICATION');
  fireEvent.click(screen.getByRole('button', { name: '查看事件载荷' }));
  const dialog = within(await screen.findByRole('dialog'));
  expect(dialog.getByText(/after-only/)).toBeTruthy();
  expect(dialog.getByRole('button', { name: '复制事件载荷 JSON' })).toBeTruthy();
  expect(screen.getByText('返回飞书事件').getAttribute('href')).toBe('/feishu-events');
});

it('事件列表支持 ID 检索及详情跳转', async () => {
  const paths = setup('/feishu-events');
  await screen.findByText('测试员工');
  expect(screen.getByLabelText('复制事件 ID')).toBeTruthy();
  expect(screen.getByLabelText('复制对象 ID')).toBeTruthy();
  const timeHeader = screen.getByText('接收时间', { selector: 'thead .ant-table-column-title' }).closest('th')!;
  expect(timeHeader.getAttribute('aria-sort')).toBeNull();
  fireEvent.click(timeHeader);
  await waitFor(() => expect(paths.some(path => path.includes('sort=asc'))).toBe(true));
  expect(screen.getByText('飞书事件连接状态')).toBeTruthy();
  expect(screen.getByText('成员变更')).toBeTruthy();
  expect(paths.some(path => path.includes('page=1') && path.includes('sort=desc'))).toBe(true);
  fireEvent.change(screen.getByPlaceholderText('搜索事件 ID 或对象 ID'), { target: { value: 'u1' } });
  await waitFor(() => expect(paths.some(path => path.startsWith('/admin/api/sync/events?') && path.includes('keyword=u1'))).toBe(true));
  fireEvent.click(await screen.findByLabelText('查看详情'));
  await screen.findByText('基本信息');
});

it('列表展开按需读取同一事件变化', async () => {
  const paths = setup('/feishu-events');
  await screen.findByText('测试员工');
  expect(paths).not.toContain('/admin/api/sync/events/event-1');
  fireEvent.click(screen.getByRole('button', { name: /Expand row|展开行/ }));
  expect(await screen.findByText('负责人名单')).toBeTruthy();
  expect(screen.queryByText('基本信息')).toBeNull();
});

it.each([['empty', '暂无可展示的字段变化'], ['failed', '事件读取失败']] as const)(
  '事件展开区分空记录和读取错误 %s', async (state, expected) => {
    const paths = setup('/feishu-events', state);
    const subject = await screen.findByText('测试员工');
    await act(async () => {
      fireEvent.click(subject.closest('tr')!.querySelector('.ant-table-row-expand-icon')!);
    });
    const expanded = document.querySelector('.ant-table-expanded-row')!;
    expect(expanded.textContent).toContain(expected);
    if (state === 'failed') {
      const retry = expanded.querySelector('button')!;
      await act(async () => { fireEvent.click(retry); });
      expect(paths.filter(path => path.endsWith('/event-1'))).toHaveLength(2);
    }
  });

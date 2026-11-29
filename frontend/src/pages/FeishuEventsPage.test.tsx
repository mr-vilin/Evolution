import { App } from 'antd';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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
  status: 'succeeded', attempts: 1, received_at: '2026-11-28T01:00:00Z', error_code: null,
};
const payload = { header: { create_time: '1795827600000' }, object: { user_id: 'u1' } };
const record = {
  id: 1, object_type: 'employee', object_id: 'u1', object_name: '事件员工',
  source: 'event', event_id: event.event_id, action: 'update', actor: '系统',
  committed_at: event.received_at, changes: [{ field: 'job_title', before: '专员', after: '主管' }],
  raw_records: [{ id: 1, object_type: 'employee', before: { job_title: '专员' }, after: { job_title: '主管' } }],
};

function setup(initialPath: string) {
  const paths: string[] = [];
  vi.stubGlobal('fetch', async (url: string) => {
    paths.push(url);
    const params = new URL(url, 'http://local').searchParams;
    if (url === '/admin/api/status') return Response.json({ data: { connection: { status: 'connected' } }, meta: {} });
    if (url === '/admin/api/sync/events/event-1') return Response.json({ data: {
      ...event, payload, format_version: 2, changes: [{ field: 'custom_attrs.x', after: null },
        { field: 'orders', before: [], after: [] }],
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

it('变更记录跳转事件详情并按事件标识查人员和部门变更', async () => {
  const paths = setup('/logs');
  const user = userEvent.setup({ pointerEventsCheck: 0 });
  await screen.findByText('历史员工');
  const links = screen.getAllByRole('button', { name: '飞书订阅事件' });
  expect(links).toHaveLength(1);
  fireEvent.click(links[0]);
  await screen.findByText('基本信息');
  expect(screen.getByText('事件载荷')).toBeTruthy();
  expect(screen.getByText('事件未提供')).toBeTruthy();
  expect(screen.getByText('null')).toBeTruthy();
  expect(screen.getAllByText('[]')).toHaveLength(2);
  expect(screen.getByText(/"user_id": "u1"/)).toBeTruthy();
  expect(screen.getByRole('button', { name: '复制事件载荷 JSON' })).toBeTruthy();
  await screen.findByText('事件员工');
  expect(screen.getByText('关联变更记录')).toBeTruthy();
  await user.click(screen.getByRole('combobox', { name: '对象类型' }));
  await user.click(screen.getByText('部门', { selector: '.ant-select-item-option-content' }));
  await screen.findByText('事件部门');
  expect(paths.some(path => path.includes('object_type=department') && path.includes('event_id=event-1'))).toBe(true);
  expect(screen.getByText('返回飞书事件').getAttribute('href')).toBe('/feishu-events');
});

it('事件列表支持 ID 检索及详情跳转', async () => {
  const paths = setup('/feishu-events');
  await screen.findByText('event-1');
  expect(screen.getByText('飞书事件连接状态')).toBeTruthy();
  expect(screen.getByText('人员变更')).toBeTruthy();
  expect(paths.some(path => path.includes('page=1') && path.includes('sort=desc'))).toBe(true);
  fireEvent.change(screen.getByPlaceholderText('搜索事件 ID 或对象 ID'), { target: { value: 'u1' } });
  await waitFor(() => expect(paths.some(path => path.startsWith('/admin/api/sync/events?') && path.includes('keyword=u1'))).toBe(true));
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' }));
  await screen.findByText('基本信息');
});

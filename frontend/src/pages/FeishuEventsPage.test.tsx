import { App } from 'antd';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import FeishuEventsPage from './FeishuEventsPage';
import FeishuEventDetailPage from './FeishuEventDetailPage';
import LogsPage from './LogsPage';
import type { FeishuEventDetail } from '../components/FeishuEventPresentation';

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
  old_object: { leader_user_id: null, leaders: [], order: 0, status: { a: true, b: false }, removed: false,
    avatar: { avatar_72: 'https://example.test/old.png' } },
  object: { leader_user_id: 'ou-one', leaders: [{ leader_type: 2, leader_id: 'ou-two' },
    { leaderType: 1, leaderID: 'ou-one' }], order: 2, status: { b: false, a: true }, added: 'after-only',
    avatar: { avatar_72: '', avatar_240: 'https://example.test/current.png' } },
} };
const record = {
  id: 1, object_type: 'employee', object_id: 'u1', object_name: '事件员工',
  source: 'event', event_id: event.event_id, action: 'update', actor: '系统',
  committed_at: event.received_at, changes: [{ field: 'job_title', before: '专员', after: '主管' }],
  raw_records: [{ id: 1, object_type: 'employee', before: { job_title: '专员' }, after: { job_title: '主管' } }],
};

function setup(initialPath: string, detailState?: 'empty' | 'failed', detailOverrides?: Partial<FeishuEventDetail>) {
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
      ...detailOverrides,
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
  const avatar = within(changes.getByText('avatar').closest('tr')!);
  expect(avatar.getByRole('img', { name: '事件前头像' }).getAttribute('src')).toBe('https://example.test/old.png');
  expect(avatar.getByRole('img', { name: '事件后头像' }).getAttribute('src')).toBe('https://example.test/current.png');
  expect(avatar.queryByText(/https:\/\//)).toBeNull();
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

it.each(['/feishu-events', '/feishu-events/event-1'])('成员部门在 %s 合并显示前后名称与主部门', async path => {
  setup(path, undefined, {
    event_type: 'contact.user.updated_v3',
    payload: { event: {
      old_object: { orders: [{ department_id: 'od-z', is_primary_dept: true }], department_ids: ['od-z', 'od-a'] },
      object: { orders: [{ department_id: 'od-a', is_primary_dept: true }], department_ids: ['od-z', 'od-a', 'od-x'] },
    } },
    field_labels: { departments: '部门', orders: '部门归属及主部门', department_ids: '所属部门' },
    department_change: {
      before: [{ id: 'od-z', name: 'Z 门店', primary: true }, { id: 'od-a', name: 'A 门店', primary: false }],
      after: [{ id: 'od-a', name: 'A 门店', primary: true }, { id: 'od-x', name: '新增门店', primary: false },
        { id: 'od-z', name: 'Z 门店', primary: false }],
    },
  });
  if (path === '/feishu-events') {
    await screen.findByText('测试员工');
    fireEvent.click(screen.getByRole('button', { name: /Expand row|展开行/ }));
  }
  const changes = within((await screen.findByRole('columnheader', { name: '事件前' })).closest('table')!);
  const cells = within(changes.getByRole('cell', { name: '部门' }).closest('tr')!).getAllByRole('cell');
  expect(cells[1].textContent).toBe('Z 门店主部门/A 门店');
  expect(cells[2].textContent).toBe('A 门店主部门/新增门店/Z 门店');
  expect(changes.getAllByRole('row')).toHaveLength(2);
});

it('成员新增的列表展开显示新增字段和头像', async () => {
  setup('/feishu-events', undefined, {
    event_type: 'contact.user.created_v3',
    payload: { event: { object: {
      name: '新成员甲',
      avatar: { avatar_72: 'https://example.test/new-member.png', avatar_origin: 'https://example.test/full.png' },
    } } },
    field_labels: { name: '名称', avatar: '头像' },
  });
  await screen.findByText('测试员工');
  fireEvent.click(screen.getByRole('button', { name: /Expand row|展开行/ }));
  const name = await screen.findByText('新成员甲');
  expect(name.closest('tr')?.textContent).toBe('名称-新成员甲');
  const avatar = within(screen.getByText('头像').closest('tr')!);
  expect(avatar.getByText('-')).toBeTruthy();
  expect(avatar.getByRole('img', { name: '事件后头像' }).getAttribute('src')).toBe('https://example.test/new-member.png');
});

it('部门新增详情对比保留有效的零值和布尔值', async () => {
  setup('/feishu-events/event-1', undefined, {
    event_type: 'contact.department.created_v3',
    payload: { event: { object: { order: 0, is_root: false } } },
  });
  const changes = within((await screen.findByRole('columnheader', { name: '事件前' })).closest('table')!);
  expect(changes.getByText('同级部门排序').closest('tr')?.textContent).toBe('同级部门排序-0');
  expect(changes.getByText('is_root').closest('tr')?.textContent).toBe('is_root-false');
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

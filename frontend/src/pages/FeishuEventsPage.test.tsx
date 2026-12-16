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

it('事件列表支持对象名称和 ID 检索及详情跳转', async () => {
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
  const search = screen.getByPlaceholderText('搜索对象名称、事件 ID 或对象 ID');
  fireEvent.change(search, { target: { value: ' 员工 ' } });
  await waitFor(() => expect(paths.some(path => {
    const params = new URL(path, 'http://local').searchParams;
    return params.get('keyword') === '员工' && params.get('page') === '1' && params.get('sort') === 'asc';
  })).toBe(true));
  fireEvent.change(search, { target: { value: 'u1' } });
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

it.each(['/feishu-events', '/feishu-events/event-1'])('在 %s 的事件前后仅为空字符串显示「空」标签，缺失字段保留短横', async path => {
  setup(path, undefined, {
    event_type: 'contact.user.updated_v3',
    payload: { event: {
      old_object: { job_title: '', nickname: '空', removed: '', join_time: '' },
      object: { job_title: '门店负责人', nickname: '', join_time: 0 },
    } },
    field_labels: { job_title: '职务', nickname: '昵称', removed: '已移除字段', join_time: '入职时间' },
  });
  if (path === '/feishu-events') {
    await screen.findByText('测试员工');
    fireEvent.click(screen.getByRole('button', { name: /Expand row|展开行/ }));
  }
  const cells = (label: string) => within(screen.getByText(label).closest('tr')!).getAllByRole('cell');
  await screen.findByText('门店负责人');
  expect(cells('职务')[1].querySelector('.ant-tag')?.textContent).toBe('空');
  expect(cells('职务')[2].textContent).toBe('门店负责人');
  expect(cells('昵称')[1].textContent).toBe('空');
  expect(cells('昵称')[1].querySelector('.ant-tag')).toBeNull();
  expect(cells('昵称')[2].querySelector('.ant-tag')?.textContent).toBe('空');
  expect(cells('已移除字段')[2].textContent).toBe('-');
  expect(cells('入职时间')[1].querySelector('.ant-tag')?.textContent).toBe('空');
  expect(cells('入职时间')[2].textContent).toBe('-');
});

it.each(['/feishu-events', '/feishu-events/event-1'])('成员新增在 %s 的状态按固定顺序分行展示中文是非值', async path => {
  setup(path, undefined, {
    event_type: 'contact.user.created_v3',
    payload: { event: { object: { status: {
      is_activated: false, is_frozen: false, is_resigned: false, is_unjoin: true, is_exited: false,
    } } } },
    field_labels: { status: '状态', is_frozen: '账号冻结', is_activated: '账号激活' },
  });
  if (path === '/feishu-events') {
    await screen.findByText('测试员工');
    fireEvent.click(screen.getByRole('button', { name: /Expand row|展开行/ }));
  }
  const cells = within((await screen.findByText('退出企业：否')).closest('tr')!).getAllByRole('cell');
  expect(cells[0].textContent).toBe('状态');
  expect(cells[1].textContent).toBe('-');
  expect(Array.from(cells[2].children, child => child.textContent)).toEqual([
    '退出企业：否', '账号冻结：否', '未加入：是', '离职状态：否', '账号激活：否',
  ]);
});

it('成员状态变化沿用配置名称，按两侧实际字段展示，未提供的状态不推断为否', async () => {
  setup('/feishu-events/event-1', undefined, {
    event_type: 'contact.user.updated_v3',
    payload: { event: {
      old_object: { status: { is_frozen: false, is_exited: null } },
      object: { status: { is_frozen: true, other_flag: false } },
    } },
    field_labels: { status: '成员状态', is_frozen: '冻结标志' },
  });
  const cells = within((await screen.findByText('成员状态')).closest('tr')!).getAllByRole('cell');
  expect(cells[1].textContent).toBe('退出企业：-冻结标志：否');
  expect(cells[2].textContent).toBe('冻结标志：是other_flag：否');
});

it.each(['/feishu-events', '/feishu-events/event-1'])('自定义字段在 %s 以完整前后快照分行展示', async path => {
  const store = { id: 'C-store', type: 'TEXT', value: { text: '加盟店' } };
  const role = { id: 'C-role', type: 'ENUMERATION', value: { option_id: 'internal', option_value: '盟友' } };
  setup(path, undefined, {
    event_type: 'contact.user.updated_v3',
    payload: { event: { old_object: { custom_attrs: [store] }, object: { custom_attrs: [store, role] } } },
    field_labels: { custom_attrs: '自定义字段', 'custom_attrs.C-store': '门店属性', 'custom_attrs.C-role': '权限角色' },
    changes: [{ field: 'custom_attrs.C-role', after: role }],
  });
  if (path === '/feishu-events') {
    await screen.findByText('测试员工');
    fireEvent.click(screen.getByRole('button', { name: /Expand row|展开行/ }));
  }
  const row = (await screen.findByText('自定义字段')).closest('tr')!;
  const cells = within(row).getAllByRole('cell');
  expect(cells[1].textContent).toBe('门店属性：加盟店');
  expect(Array.from(cells[2].children, child => child.textContent)).toEqual(['门店属性：加盟店', '权限角色：盟友']);
  expect(row.textContent).not.toMatch(/C-store|C-role|internal|option_value/);
});

it('删除自定义字段时保留原值，未知 ID 回退且空值显示短横', async () => {
  const attrs = [{ id: 'external', value: { text: '  ' } }, { id: 'count', value: 0 }, { id: 'enabled', value: false }];
  setup('/feishu-events/event-1', undefined, {
    event_type: 'contact.user.updated_v3',
    payload: { event: { old_object: { custom_attrs: attrs }, object: { custom_attrs: [] } } },
    changes: attrs.map(item => ({ field: 'custom_attrs.' + item.id, before: item })),
  });
  const cells = within((await screen.findByText('自定义字段')).closest('tr')!).getAllByRole('cell');
  expect(cells[1].textContent).toBe('external：-count：0enabled：false');
  expect(cells[2].textContent).toBe('-');
});

it('成员新增的列表展开保留自动列宽，入职时间按北京时间显示', async () => {
  setup('/feishu-events', undefined, {
    event_type: 'contact.user.created_v3',
    payload: { event: { object: {
      name: '新成员甲',
      join_time: 1796256000,
      avatar: { avatar_72: 'https://example.test/new-member.png', avatar_origin: 'https://example.test/full.png' },
    } } },
    field_labels: { name: '名称', avatar: '头像', join_time: '入职时间' },
  });
  await screen.findByText('测试员工');
  fireEvent.click(screen.getByRole('button', { name: /Expand row|展开行/ }));
  const name = await screen.findByText('新成员甲');
  expect(name.closest('tr')?.textContent).toBe('名称-新成员甲');
  expect(name.closest('table')!.querySelector('col[style*="width"]')).toBeNull();
  expect(screen.getByText('入职时间').closest('tr')?.textContent).toBe('入职时间-2026-12-03 08:00:00');
  const avatar = within(screen.getByText('头像').closest('tr')!);
  expect(avatar.getByText('-')).toBeTruthy();
  expect(avatar.getByRole('img', { name: '事件后头像' }).getAttribute('src')).toBe('https://example.test/new-member.png');
});

it.each([
  ['1795392000', 1796256000, '2026-11-23 08:00:00', '2026-12-03 08:00:00'],
  [0, 'invalid', '-', '-'],
])('成员变更详情格式化入职时间 %s → %s', async (before, after, expectedBefore, expectedAfter) => {
  setup('/feishu-events/event-1', undefined, {
    event_type: 'contact.user.updated_v3',
    payload: { event: { old_object: { join_time: before }, object: { join_time: after } } },
    field_labels: { join_time: '入职时间' },
  });
  const row = (await screen.findByText('入职时间')).closest('tr')!;
  expect(within(row).getAllByRole('cell').map(cell => cell.textContent)).toEqual(['入职时间', expectedBefore, expectedAfter]);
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

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import WechatMiniProgramsPage from './WechatMiniProgramsPage';

const base = '/admin/api/wechat/miniprograms';
const first = { appid: 'wxbdb25e171b178bb0', name: '第一家小程序', orders: null };
const second = { appid: 'wx1234567890abcdef', name: '第二家小程序', orders: { shipping: null } };

function json(data: unknown, meta = {}) {
  return Promise.resolve(new Response(JSON.stringify({ data, meta })));
}

afterEach(() => vi.unstubAllGlobals());

it('saves and clears the shared webhook without echoing its previous value', async () => {
  let configured = false;
  const updates: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn((path: string, options?: RequestInit) => {
    if (path === base) return json([]);
    expect(path).toBe(base + '/notification-webhook');
    if (options?.method === 'PUT') {
      const body = JSON.parse(String(options.body));
      updates.push(body);
      configured = body.url != null;
    }
    return json({ configured });
  }));
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);
  const open = screen.getByRole('button', { name: '通知总配置' });
  await user.click(open);
  const input = await screen.findByLabelText('消息推送 Webhook 地址');
  await user.type(input, 'https://example.com/hook');
  await user.click(screen.getByRole('button', { name: /^保\s*存$/ }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  await user.click(open);
  expect(await screen.findByLabelText('消息推送 Webhook 地址')).toHaveValue('');
  await user.click(screen.getByLabelText('清除地址和密钥并停止全部推送'));
  await user.click(screen.getByRole('button', { name: /^保\s*存$/ }));
  await waitFor(() => expect(updates).toEqual([{ url: 'https://example.com/hook' }, { url: null }]));
});

it('enables and disables signatures on a saved webhook without exposing either credential', async () => {
  let signed = false;
  const updates: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn((path: string, options?: RequestInit) => {
    if (path === base) return json([]);
    if (options?.method === 'PUT') {
      const body = JSON.parse(String(options.body));
      updates.push(body);
      signed = Boolean(body.signing_secret);
    }
    return json({ configured: true, signature_enabled: signed });
  }));
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);
  const open = screen.getByRole('button', { name: '通知总配置' });
  const save = () => user.click(screen.getByRole('button', { name: /^保\s*存$/ }));
  await user.click(open);
  await user.click(await screen.findByLabelText('签名校验'));
  await save();
  expect(await screen.findByText('请填写签名密钥')).toBeInTheDocument();
  await user.type(screen.getByLabelText('签名密钥'), 'demo-secret');
  await save();
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  await user.click(open);
  expect(await screen.findByLabelText('签名密钥')).toHaveValue('');
  await user.type(screen.getByLabelText('消息推送 Webhook 地址'), 'https://example.org/hook');
  await save();
  expect(await screen.findByText('更换地址时请重新填写签名密钥')).toBeInTheDocument();
  await user.clear(screen.getByLabelText('消息推送 Webhook 地址'));
  await user.click(screen.getByLabelText('签名校验'));
  await save();
  await waitFor(() => expect(updates).toEqual([{ signing_secret: 'demo-secret' }, { signing_secret: null }]));
});

it('updates both quota rules independently in program settings', async () => {
  let rules: Record<string, number | null> = { quick: 100, real_time: null };
  vi.stubGlobal('fetch', vi.fn((path: string, options?: RequestInit) => {
    if (path === base) return json([first]);
    if (path.endsWith('/settings')) {
      if (options?.method === 'PATCH') rules = JSON.parse(String(options.body)).notifications;
      return json({ ...first, notifications: rules, credential: { mode: 'secret' } });
    }
    return json({ connected: true, quick: { value: '50' }, real_time: { value: '10' } });
  }));
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);
  await user.click(await screen.findByRole('button', { name: '设置' }));
  await user.click(await screen.findByRole('tab', { name: '余量通知' }));
  expect(screen.getByLabelText('每日通知时间（北京时间）')).toHaveValue('10:00');
  expect(await screen.findByLabelText('手机号快速验证组件提醒阈值（次）')).toHaveValue('100');
  await user.click(screen.getByLabelText('手机号快速验证组件余量提醒'));
  await user.click(screen.getByLabelText('手机号实时验证组件余量提醒'));
  await user.click(screen.getByRole('tab', { name: '基础设置' }));
  await user.click(screen.getByRole('button', { name: /^保\s*存$/ }));
  expect(await screen.findByText('请填写此项')).toBeInTheDocument();
  expect(screen.getByRole('tab', { name: '余量通知' })).toHaveAttribute('aria-selected', 'true');
  await user.type(screen.getByLabelText('手机号实时验证组件提醒阈值（次）'), '20');
  await user.click(screen.getByRole('button', { name: /^保\s*存$/ }));
  await waitFor(() => expect(rules).toEqual({ quick: null, real_time: 20 }));
});

it('adds the first program in the same page and preserves the read-only order option', async () => {
  const apps: Array<typeof second> = [];
  const fetch = vi.fn((path: string, options?: RequestInit) => {
    if (path === base && options?.method === 'POST') {
      expect(JSON.parse(String(options.body))).toEqual({
        appid: second.appid, name: second.name,
        credential: { mode: 'url', url: 'https://example.com/token' },
        orders: { shipping: null },
      });
      apps.push(second);
      return json(second);
    }
    if (path === base) return json(apps);
    if (path.includes('/shipping-runs')) return json([], { total: 0, page_size: 10 });
    return json({
      connected: true, checked_at: '2026-12-11T03:00:00Z',
      quick: { value: '5' }, real_time: { value: '0' }, pending: { value: 0 },
    });
  });
  vi.stubGlobal('fetch', fetch);
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);

  await user.click(await screen.findByRole('button', { name: '添加小程序' }));
  const modal = screen.getByRole('dialog');
  expect(modal.closest('.ant-modal-centered')).toBeInTheDocument();
  const dialog = within(modal);
  await user.type(dialog.getByLabelText('小程序名称'), second.name);
  await user.type(dialog.getByLabelText('AppID'), second.appid);
  await user.type(dialog.getByLabelText('取令牌地址'), 'https://example.com/token');
  await user.click(dialog.getByRole('tab', { name: '订单设置' }));
  await user.click(dialog.getByRole('checkbox', { name: '订单发货' }));
  expect(dialog.getByRole('checkbox', { name: '自动上报发货' })).not.toBeChecked();
  expect(dialog.queryByLabelText('商品描述')).not.toBeInTheDocument();
  await user.click(dialog.getByRole('button', { name: /^添\s*加$/ }));
  expect(await screen.findByText(second.name)).toBeInTheDocument();
  expect(screen.queryByRole('radio')).not.toBeInTheDocument();
  expect(await screen.findByText('待发货订单')).toBeInTheDocument();
  expect(screen.queryByText('发货任务执行记录')).not.toBeInTheDocument();
});

it('preserves edits across tabs and saves only changed fields without resending masked credentials', async () => {
  let saved = second;
  const settingsPath = `${base}/${second.appid}/settings`;
  const fetch = vi.fn((path: string, options?: RequestInit) => {
    if (path === base) return json([saved]);
    if (path === settingsPath) {
      if (options?.method === 'PATCH') {
        expect(JSON.parse(String(options.body))).toEqual({ name: '新名称', orders: null });
        saved = { ...saved, name: '新名称' };
        return json(saved);
      }
      return json({ ...saved, credential: { mode: 'url', masked_url: 'https://example.com/****oken' } });
    }
    return json({ connected: true, quick: { value: '5' }, real_time: { value: '0' } });
  });
  vi.stubGlobal('fetch', fetch);
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);
  await user.click(await screen.findByRole('button', { name: '设置' }));
  const dialog = within(await screen.findByRole('dialog', { name: '设置' }));
  const name = await dialog.findByRole('textbox', { name: '小程序名称' });
  expect(name).toHaveValue(second.name);
  expect(dialog.getByRole('tab', { name: '基础设置' })).toHaveAttribute('aria-selected', 'true');
  expect(dialog.getAllByRole('tab')).toHaveLength(3);
  expect(dialog.getByRole('radio', { name: 'URL 地址' })).toBeChecked();
  expect(dialog.getByLabelText('取令牌地址')).toHaveAttribute('placeholder', 'https://example.com/****oken');
  expect(dialog.queryByLabelText('Bearer Token（选填）')).not.toBeInTheDocument();
  await user.clear(name);
  await user.type(name, '新名称');
  await user.click(dialog.getByRole('tab', { name: '订单设置' }));
  await user.click(dialog.getByRole('checkbox', { name: '订单发货' }));
  await user.click(dialog.getByRole('button', { name: /^保\s*存$/ }));
  expect(await screen.findByText('新名称')).toBeInTheDocument();
});

it('shows each program independently and opens its shipping records from the order count', async () => {
  const scheduled = { ...second, orders: { shipping: { time: '22:00', item_description: '配送物料' } } };
  const fetch = vi.fn((path: string) => {
    if (path === base) return json([first, scheduled]);
    const isSecond = path.includes(second.appid);
    if (path.includes('/shipping-runs')) {
      return isSecond ? json([{
        business_date: '2026-12-11', started_at: '2026-12-11T01:00:00Z', finished_at: '2026-12-11T01:01:00Z',
        status: 'partial', processed: 3, succeeded: 1, failed: 1, unconfirmed: 1,
      }], { total: 1, page_size: 10 }) : json([], { total: 0, page_size: 10 });
    }
    return json({
      connected: true, checked_at: '2026-12-11T03:00:00Z',
      quick: { value: isSecond ? '222' : '111' },
      real_time: { value: '0' }, pending: isSecond ? { value: 4 } : null,
    });
  });
  vi.stubGlobal('fetch', fetch);
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);

  expect(await screen.findByText('111')).toBeInTheDocument();
  expect(await screen.findByText('222')).toBeInTheDocument();
  expect(screen.queryByRole('radio')).not.toBeInTheDocument();
  expect(screen.getByText('未开启')).toBeInTheDocument();
  expect(screen.getByText('待发货订单（10:00 PM）')).toBeInTheDocument();
  const appid = screen.getByText('wx12****cdef');
  const identity = screen.getByText(second.name).closest<HTMLElement>('.wechat-mini-program-identity')!;
  expect(identity).toContainElement(appid);
  expect(within(identity).getByText('已连接').compareDocumentPosition(appid) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  await user.click(within(appid.parentElement!).getByRole('button', { name: '复制 AppID' }));
  expect(await navigator.clipboard.readText()).toBe(second.appid);
  const viewHistory = screen.getByRole('button', { name: '查看发货任务记录' });
  expect(viewHistory).toHaveTextContent('');
  expect(within(viewHistory.parentElement!).getByText('单')).toBeInTheDocument();
  await user.click(viewHistory);
  expect(await screen.findByText('2026-12-11 09:00:00')).toBeInTheDocument();
  const historyModal = screen.getByRole('dialog');
  expect(historyModal.closest('.ant-modal-centered')).toBeInTheDocument();
  expect(within(historyModal).getAllByRole('columnheader').map(header => header.textContent)).toEqual([
    '任务ID', '状态', '处理订单', '成功', '失败', '待核实', '失败原因', '开始时间', '结束时间', '操作',
  ]);
  expect(within(historyModal).getByText(`${second.appid}/2026-12-11`)).toBeInTheDocument();
  const startTime = within(historyModal).getByRole('columnheader', { name: '开始时间' });
  const endTime = within(historyModal).getByRole('columnheader', { name: '结束时间' });
  expect(startTime).not.toHaveAttribute('aria-sort');
  expect(endTime).not.toHaveAttribute('aria-sort');
  expect(fetch.mock.calls.some(([path]) => path.includes('order_by=started_at&sort=desc'))).toBe(true);
  await user.click(endTime);
  expect(endTime).toHaveAttribute('aria-sort', 'descending');
  expect(fetch.mock.calls.some(([path]) => path.includes('order_by=finished_at&sort=desc'))).toBe(true);
  await user.click(screen.getByRole('button', { name: '刷新' }));
  expect(await screen.findByText('222')).toBeInTheDocument();
  expect(fetch.mock.calls.filter(([path]) => path.includes(`${second.appid}/overview`))).toHaveLength(2);
});

it('confirms the retry scope and refreshes the shipping history after queueing', async () => {
  const scheduled = { ...second, orders: { shipping: { time: '10:00', item_description: '配送物料' } } };
  const requests: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn((path: string, options?: RequestInit) => {
    if (path === base) return json([scheduled]);
    if (options?.method === 'POST') {
      requests.push([path, JSON.parse(String(options.body))]);
      return json({});
    }
    if (path.includes('/shipping-runs')) return json([{
      business_date: '2026-12-23', started_at: '2026-12-23T02:00:13Z', finished_at: '2026-12-23T02:00:14Z',
      status: 'failed', processed: 0, succeeded: 0, failed: 0, unconfirmed: 0, revision: 2,
      failure_reason: '获取待发货订单：微信令牌无效或已过期（40001）',
      retry_at: '2026-12-23T02:15:14Z', retry_count: 0, retry_scope: requests.length ? null : 'pending',
      retry_kind: requests.length ? 'manual' : 'auto',
    }], { total: 1 });
    return json({ connected: true, pending: { value: 1 }, quick: { value: 0 }, real_time: { value: 0 } });
  }));
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);
  await user.click(await screen.findByRole('button', { name: '查看发货任务记录' }));
  expect(await screen.findByText(/40001/)).toBeInTheDocument();
  expect(screen.getByText(/第 1\/3 次重试 · 10:15:14/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '重新执行' }));
  expect(await screen.findByText(/当前全部待发货订单/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: /取\s*消/ }));
  expect(requests).toEqual([]);
  await user.click(screen.getByRole('button', { name: '重新执行' }));
  await user.click(await screen.findByRole('button', { name: '确认执行' }));
  expect(await screen.findByText('已排队')).toBeInTheDocument();
  expect(requests).toEqual([[`${base}/${second.appid}/shipping-runs/2026-12-23/retry`, { revision: 2 }]]);
  expect(screen.queryByRole('button', { name: '重新执行' })).not.toBeInTheDocument();
});

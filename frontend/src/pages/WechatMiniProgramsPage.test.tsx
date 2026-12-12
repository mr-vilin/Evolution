import { render, screen, within } from '@testing-library/react';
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
  const dialog = within(screen.getByRole('dialog'));
  await user.type(dialog.getByLabelText('小程序名称'), second.name);
  await user.type(dialog.getByLabelText('AppID'), second.appid);
  await user.type(dialog.getByLabelText('取令牌地址'), 'https://example.com/token');
  await user.click(dialog.getByRole('checkbox', { name: '订单发货' }));
  expect(dialog.getByRole('checkbox', { name: '自动上报发货' })).not.toBeChecked();
  expect(dialog.queryByLabelText('商品描述')).not.toBeInTheDocument();
  await user.click(dialog.getByRole('button', { name: /^添\s*加$/ }));
  expect(await screen.findByRole('radio', { name: second.name })).toBeChecked();
  expect(await screen.findByText('待发货订单')).toBeInTheDocument();
  expect(screen.queryByText('发货任务执行记录')).not.toBeInTheDocument();
});

it('switches metrics and shipping records with the radio and refreshes the selected program', async () => {
  const fetch = vi.fn((path: string) => {
    if (path === base) return json([first, second]);
    const selectedSecond = path.includes(second.appid);
    if (path.includes('/shipping-runs')) {
      return selectedSecond ? json([{
        business_date: '2026-12-11', started_at: '2026-12-11T01:00:00Z', finished_at: '2026-12-11T01:01:00Z',
        status: 'partial', processed: 3, succeeded: 1, failed: 1, unconfirmed: 1,
      }], { total: 1, page_size: 10 }) : json([], { total: 0, page_size: 10 });
    }
    return json({
      connected: true, checked_at: '2026-12-11T03:00:00Z',
      quick: { value: selectedSecond ? '222' : '111' },
      real_time: { value: '0' }, pending: selectedSecond ? { value: 4 } : null,
    });
  });
  vi.stubGlobal('fetch', fetch);
  const user = userEvent.setup();
  render(<WechatMiniProgramsPage />);

  expect(await screen.findByText('111')).toBeInTheDocument();
  expect(screen.getByRole('radio', { name: first.name })).toBeChecked();
  expect(screen.getAllByText('待发货订单')).toHaveLength(2);
  await user.click(screen.getByRole('radio', { name: second.name }));
  expect(await screen.findByText('222')).toBeInTheDocument();
  expect(screen.getByText('111')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '查看' }));
  expect(await screen.findByText('2026-12-11 09:00:00')).toBeInTheDocument();
  expect(screen.getByRole('columnheader', { name: '待核实' })).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: '刷新' }));
  expect(await screen.findByText('222')).toBeInTheDocument();
  expect(fetch.mock.calls.filter(([path]) => path.includes(`${second.appid}/overview`))).toHaveLength(2);
});

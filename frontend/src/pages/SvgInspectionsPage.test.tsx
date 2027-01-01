import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import { ConfigProvider } from 'antd';
import SvgInspectionsPage from './SvgInspectionsPage';

const root = '/admin/api/svg-inspections';
const sample = { inspection_id: 'abc', sender: '海报系统', file_name: '海报.svg', status: 'fail',
  has_reference: true, has_preview: true, reason: '少了杯子', issues: ['数量不一致'], prompt_version: 1,
  sent_at: '2026-12-30T23:10:00Z', received_at: '2026-12-30T23:11:00Z', prompt: '检查杯子' };

afterEach(() => vi.unstubAllGlobals());

function mount(list?: (page: number) => { data: unknown[]; meta: { total: number } }) {
  const writes: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    const json = (data: unknown) => new Response(JSON.stringify({ data, meta: { total: 1 } }));
    if (init?.body) writes.push(JSON.parse(String(init.body)));
    if (path === root + '/senders') return json(init?.method === 'POST'
      ? { id: 1, name: '新系统', active: true, key: 'once-only-key' } : []);
    if (path === root + '/prompt') return json({ version: 1, text: '检查杯子' });
    if (path.endsWith('/files/source')) return new Response('<svg><text>hello</text></svg>');
    if (path === root + '/abc') return json(sample);
    if (list) return new Response(JSON.stringify(list(Number(new URL(path, 'https://test.local').searchParams.get('page')))));
    return json([sample]);
  }));
  render(<ConfigProvider theme={{ token: { motion: false } }}><SvgInspectionsPage /></ConfigProvider>);
  return { writes, user: userEvent.setup() };
}

it('筛选后末页清空时校正页码', async () => {
  let total = 21;
  const { user } = mount(page => ({
    data: page === 2 && total === 20 ? [] : [{ ...sample, file_name: '画面' + page + '.svg' }], meta: { total },
  }));
  await user.click(await screen.findByTitle('2'));
  expect(await screen.findByText('画面2.svg')).toBeInTheDocument();
  total = 20;
  await user.click(screen.getByRole('button', { name: '刷新' }));
  expect(await screen.findByText('画面1.svg')).toBeInTheDocument();
});

it('展示当天收件、图像对比和纯文本源码', async () => {
  const { user } = mount();
  expect(await screen.findByText('海报.svg')).toBeVisible();
  await user.click(screen.getByRole('button', { name: '对照' }));
  const dialog = within(await screen.findByRole('dialog'));
  await waitFor(() => expect(dialog.getByText('数量不一致')).toBeVisible());
  expect(dialog.getByAltText('参考图')).toHaveAttribute('src', root + '/abc/files/reference');
  await user.click(dialog.getByText('SVG 源码'));
  expect(await dialog.findByText('<svg><text>hello</text></svg>')).toBeInTheDocument();
  expect(document.querySelector('.svg-source svg')).toBeNull();
});

it('提示词以可编辑文本及当前版本发布', async () => {
  const { writes, user } = mount();
  await user.click(screen.getByText('检测提示词'));
  const input = await screen.findByDisplayValue('检查杯子');
  await user.type(input, '数量');
  await user.click(screen.getByText('保存并启用'));
  await waitFor(() => expect(writes).toEqual([{ version: 1, text: '检查杯子数量' }]));
});

it('新建发送方后密钥只在当前弹窗显示', async () => {
  const { user } = mount();
  await user.click(screen.getByText('发送方管理'));
  await user.type(screen.getByLabelText('发送方名称'), '新系统');
  await user.click(screen.getByText('生成 Key'));
  await waitFor(() => expect(screen.getByText('once-only-key')).toBeVisible());
  await user.click(screen.getByText('已保存'));
  expect(screen.queryByText('once-only-key')).toBeNull();
});

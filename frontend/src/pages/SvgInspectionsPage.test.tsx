import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom/vitest';
import { afterEach, expect, it, vi } from 'vitest';
import { ConfigProvider } from 'antd';
import SvgInspectionsPage from './SvgInspectionsPage';

const root = '/admin/api/svg-inspections';
const sample = { inspection_id: 'abc', sender: '海报系统', account: 'poster@test', checked_at: '2026-12-30T23:11:30Z', file_name: '海报.svg', status: 'fail',
  has_reference: true, has_preview: true, reason: '少了杯子', issues: ['数量不一致'], prompt_version: 1,
  sent_at: '2026-12-30T23:10:00Z', received_at: '2026-12-30T23:11:00Z', prompt: '检查杯子' };

afterEach(() => vi.unstubAllGlobals());

function mount(list?: (page: number) => { data: unknown[]; meta: { total: number } }, chatId: string | null = null) {
  const writes: unknown[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string, init?: RequestInit) => {
    const json = (data: unknown) => new Response(JSON.stringify({ data, meta: { total: 1 } }));
    if (init?.body) writes.push(JSON.parse(String(init.body)));
    if (path === root + '/senders') return json(init?.method === 'POST'
      ? { id: 1, name: '新系统', active: true, key: 'once-only-key' } : []);
    if (path === root + '/feishu-group') return json({ version: chatId ? 'v1' : '', chat_id: chatId, name: null });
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
    data: page === 2 && total === 20 ? [] : [{ ...sample, sender: '系统' + page }], meta: { total },
  }));
  await user.click(await screen.findByTitle('2'));
  expect(await screen.findByText('系统2')).toBeInTheDocument();
  total = 20;
  await user.click(screen.getByRole('button', { name: '刷新' }));
  expect(await screen.findByText('系统1')).toBeInTheDocument();
});

it('展示当天收件、图像对比和纯文本源码', async () => {
  const { user } = mount();
  expect(await screen.findByText('海报系统')).toBeVisible();
  expect(screen.getByText('poster@test')).toBeVisible();
  expect(screen.queryByText('海报.svg')).toBeNull();
  expect(screen.getAllByRole('columnheader').map(node => node.textContent)).toEqual([
    'SVG 预览', '发送方', '账号', '检测结果', '检测报告', '发送时间', '检测时间', '操作',
  ]);
  expect(screen.getByText('不合格').closest('td')).toHaveTextContent(/^不合格$/);
  await user.click(screen.getByRole('button', { name: '查看详情' }));
  const dialog = within(await screen.findByRole('dialog'));
  await waitFor(() => expect(dialog.getByText('数量不一致')).toBeVisible());
  expect(dialog.getByText('文件名')).toBeVisible();
  expect(dialog.getByText('检测报告')).toBeVisible();
  expect(dialog.getByText('海报.svg')).toBeVisible();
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
  const { user, writes } = mount();
  await user.click(screen.getByText('API KEY管理'));
  await user.type(screen.getByLabelText('发送方名称'), '新系统');
  expect(screen.getByText('生成 API KEY').closest('button')).toBeDisabled();
  await user.type(screen.getByLabelText('发送方账号'), 'demo');
  await user.click(screen.getByText('生成 API KEY'));
  expect(writes).toEqual([{ name: '新系统', account: 'demo' }]);
  await waitFor(() => expect(screen.getByText('once-only-key')).toBeVisible());
  await user.click(screen.getByText('已保存'));
  expect(screen.queryByText('once-only-key')).toBeNull();
});

it('点击缩略图只打开看图器，没有详情信息', async () => {
  const { user } = mount();
  await user.click(await screen.findByAltText('查看 SVG 大图'));
  await waitFor(() => expect(document.querySelector('.ant-image-preview-img')).not.toBeNull());
  expect(screen.queryByText('检测详情')).toBeNull();
  expect(screen.queryByText('SVG 源码')).toBeNull();
});

it('手填飞书群 ID，校验格式并去掉粘贴的首尾空格，不请求群列表', async () => {
  const { user, writes } = mount();
  await user.click(screen.getByText('配置飞书群'));
  await user.click(await screen.findByRole('switch'));
  const input = await screen.findByRole('textbox', { name: '飞书群 ID' });
  const save = screen.getByText('保存配置').closest('button');
  expect(save).toBeDisabled();
  await user.type(input, '群名称');
  expect(input).toHaveAttribute('aria-invalid', 'true');
  expect(save).toBeDisabled();
  await user.clear(input);
  await user.paste('  oc_123456  ');
  expect(save).toBeEnabled();
  expect(vi.mocked(fetch).mock.calls.some(([path]) => path === root + '/feishu-groups')).toBe(false);
  await user.click(screen.getByText('保存配置'));
  await waitFor(() => expect(writes).toEqual([{ version: '', chat_id: 'oc_123456' }]));
});

it('回显原群 ID，关闭通知时清空目标群', async () => {
  const { user, writes } = mount(undefined, 'oc_old');
  await user.click(screen.getByText('配置飞书群'));
  expect(await screen.findByLabelText('飞书群 ID')).toHaveValue('oc_old');
  expect(screen.getByText('保存配置').closest('button')).toBeDisabled();
  await user.click(screen.getByRole('switch'));
  expect(screen.queryByLabelText('飞书群 ID')).toBeNull();
  await user.click(screen.getByText('保存配置'));
  await waitFor(() => expect(writes).toEqual([{ version: 'v1', chat_id: null }]));
});

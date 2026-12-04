import { App } from 'antd';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { EmployeeTypeSettings } from './EmployeeTypeSettings';
import { request } from '../services/http';

vi.mock('../services/http', async importOriginal => ({
  ...await importOriginal<typeof import('../services/http')>(), request: vi.fn(),
}));
beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ matches: false, addListener: vi.fn(), removeListener: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  vi.mocked(request).mockReset();
  vi.mocked(request).mockResolvedValue({ data: { permission_role: 'role', store_attribute: 'store', employee_type_options: { '1': '正式', '8': '盟友' } }, meta: {} });
});
afterEach(() => vi.unstubAllGlobals());

const button = (name: string) => screen.getByRole('button', { name });

it('默认按行显示已保存的类型，只提交当前行', async () => {
  render(<App><EmployeeTypeSettings /></App>);
  expect(await screen.findByText('正式')).toBeTruthy();
  expect(screen.queryAllByRole('textbox')).toHaveLength(0);
  fireEvent.click(button('编辑 1'));
  fireEvent.change(screen.getByLabelText('显示名称'), { target: { value: ' 全职人员 ' } });
  fireEvent.click(button('保存 1'));
  await waitFor(() => expect(request).toHaveBeenLastCalledWith('/admin/api/settings/custom-attrs', {
    method: 'PUT', body: { employee_type_options: { '1': '全职人员', '8': '盟友' }, previous_employee_type_options: { '1': '正式', '8': '盟友' } },
  }));
});

it('重复代码按字段提示，取消后恢复原值', async () => {
  render(<App><EmployeeTypeSettings /></App>);
  fireEvent.click(await screen.findByRole('button', { name: '编辑 8' }));
  fireEvent.change(screen.getByLabelText('类型代码'), { target: { value: ' 1 ' } });
  fireEvent.click(button('保存 8'));
  expect(await screen.findByText('类型代码不能重复')).toBeTruthy();
  fireEvent.click(button('取消 8'));
  expect(screen.getByText('盟友')).toBeTruthy();
  expect(vi.mocked(request).mock.calls.filter(([, options]) => options?.method === 'PUT')).toHaveLength(0);
});

it('保存失败保留填写内容并允许重试', async () => {
  render(<App><EmployeeTypeSettings /></App>);
  fireEvent.click(await screen.findByRole('button', { name: '编辑 1' }));
  fireEvent.change(screen.getByLabelText('显示名称'), { target: { value: '我的名称' } });
  vi.mocked(request).mockRejectedValueOnce(new Error('保存暂不可用'));
  fireEvent.click(button('保存 1'));
  expect(await screen.findByText('保存暂不可用')).toBeTruthy();
  expect(screen.getByDisplayValue('我的名称')).toBeTruthy();
  expect(button('保存 1').hasAttribute('disabled')).toBe(false);
});

it('新增、改键及确认删除各自只修改选中的记录', async () => {
  let labels: Record<string, string> = { '1': '正式' };
  vi.mocked(request).mockImplementation(async (_path, options) => {
    if (options?.method === 'PUT') labels = (options.body as { employee_type_options: typeof labels }).employee_type_options;
    return { data: { employee_type_options: labels }, meta: {} };
  });
  render(<App><EmployeeTypeSettings /></App>);
  fireEvent.click(await screen.findByRole('button', { name: '新增一行' }));
  fireEvent.change(screen.getByLabelText('类型代码'), { target: { value: '2' } });
  fireEvent.change(screen.getByLabelText('显示名称'), { target: { value: '实习' } });
  fireEvent.click(button('保存 新增行'));
  fireEvent.click(await screen.findByRole('button', { name: '编辑 2' }));
  fireEvent.change(screen.getByLabelText('类型代码'), { target: { value: '3' } });
  fireEvent.click(button('保存 2'));
  fireEvent.click(await screen.findByRole('button', { name: '删除 3' }));
  expect(await screen.findByText('确认删除「3」对应的「实习」？')).toBeTruthy();
  expect(labels).toEqual({ '1': '正式', '3': '实习' });
  fireEvent.click(screen.getByRole('button', { name: /^删\s*除$/ }));
  await waitFor(() => expect(labels).toEqual({ '1': '正式' }));
  await waitFor(() => expect(screen.queryByRole('button', { name: '删除 3' })).toBeNull());
});

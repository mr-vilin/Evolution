import { App } from 'antd';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import OrganizationConfigPage from './OrganizationConfigPage';
import { request } from '../services/http';

vi.mock('../services/http', async importOriginal => ({
  ...await importOriginal<typeof import('../services/http')>(), request: vi.fn(),
}));

function openPage(tab = '') {
  return render(<MemoryRouter initialEntries={['/organization-config' + tab]}><App><OrganizationConfigPage /></App></MemoryRouter>);
}

it('默认展示连接状态和时限，按需编辑、校验及取消', async () => {
  vi.mocked(request).mockImplementation(async path => ({
    data: path.endsWith('/status') ? { connection: { status: 'normal', last_event_received_at: '2026-12-04T01:00:00Z', elapsed_minutes: 0 } } : { normal_minutes: 10, disconnect_minutes: 20 }, meta: {},
  }));
  openPage();
  expect(await screen.findByText('正常')).toBeTruthy();
  for (const [label, value] of [['最近接收', '0 分钟前'], ['断连提醒', '10 分钟后'], ['断连异常', '20 分钟后']]) {
    expect(screen.getByText(label).nextElementSibling?.textContent).toBe(value);
  }
  expect(screen.getAllByRole('tab').map(el => el.textContent)).toEqual(['飞书事件连接', '每日核对任务', '人员类型映射', '变更字段映射']);
  expect(screen.queryByRole('spinbutton')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: /编\s*辑/ }));
  fireEvent.change(screen.getByRole('spinbutton', { name: '断连异常' }), { target: { value: '10' } });
  fireEvent.click(screen.getByRole('button', { name: '保存配置' }));
  expect(await screen.findByText('断连异常时间必须大于断连提醒时间')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /取\s*消/ }));
  expect(screen.queryByRole('spinbutton')).toBeNull();
});

it('每日核对的旧链接显示时间，编辑后提交已选时间与开关', async () => {
  const schedule = { enabled: true, local_time: '03:05', timezone: 'Asia/Shanghai', updated_at: null };
  vi.mocked(request).mockImplementation(async (_path, options) => {
    if (options?.method === 'PUT') Object.assign(schedule, options.body);
    return { data: { ...schedule }, meta: {} };
  });
  openPage('?tab=schedule');
  expect(await screen.findByText('03:05')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /编\s*辑/ }));
  expect(screen.getByDisplayValue('03:05')).toBeTruthy();
  fireEvent.click(screen.getByRole('switch'));
  fireEvent.click(screen.getByRole('button', { name: '保存配置' }));
  await waitFor(() => expect(screen.getByText('已停用')).toBeTruthy());
  expect(schedule).toMatchObject({ enabled: false, local_time: '03:05', timezone: 'Asia/Shanghai' });
});

it('切换分段保留成员草稿，保存部门同名键时只提交部门快照', async () => {
  vi.mocked(request).mockImplementation(async (path, options) => {
    const labels = { name: path.endsWith('/department') ? '部门名称' : '成员名称' };
    return { data: options?.method === 'PUT' ? (options.body as { labels: typeof labels }).labels : labels, meta: {} };
  });
  openPage('?tab=change-labels');
  fireEvent.click(await screen.findByRole('button', { name: '编辑 name' }));
  fireEvent.change(screen.getByRole('textbox', { name: '显示名称' }), { target: { value: '未保存成员草稿' } });
  fireEvent.click(screen.getByRole('radio', { name: '部门字段' }));
  fireEvent.click(await screen.findByRole('button', { name: '编辑 name' }));
  fireEvent.change(screen.getByRole('textbox', { name: '显示名称' }), { target: { value: '部门新名称' } });
  fireEvent.click(screen.getByRole('button', { name: '保存 name' }));
  expect(await screen.findByText('部门新名称')).toBeTruthy();
  expect(request).toHaveBeenCalledWith('/admin/api/settings/change-field-labels/department', {
    method: 'PUT', body: { labels: { name: '部门新名称' }, previous: { name: '部门名称' }, field_order: ['name'], previous_order: ['name'] },
  });
  fireEvent.click(screen.getByRole('radio', { name: '成员字段' }));
  expect((screen.getByRole('textbox', { name: '显示名称' }) as HTMLInputElement).value).toBe('未保存成员草稿');
});

it('数字字段键可调序、取消和保存，重新打开后按服务器顺序显示', async () => {
  const labels = { '1': '一', '2': '二', name: '姓名' };
  let order = ['2', 'name', '1'];
  vi.mocked(request).mockImplementation(async (_path, options) => {
    if (options?.method === 'PUT') order = (options.body as { field_order: string[] }).field_order;
    return { data: labels, meta: { field_order: order } };
  });
  const view = openPage('?tab=change-labels');
  const click = async (name: string) => {
    const control = name.includes(' ') ? screen.getByLabelText(name) : await screen.findByText(name);
    fireEvent.click(control);
  };
  const keys = () => screen.getAllByRole('row').slice(1).map(row => row.firstElementChild?.textContent);
  await click('调整排序');
  expect(keys()).toEqual(['2', 'name', '1']);
  await click('上移 name');
  expect(keys()).toEqual(['name', '2', '1']);
  await click('取消排序');
  expect(keys()).toEqual(['2', 'name', '1']);
  await click('调整排序');
  await click('下移 2');
  await click('保存排序');
  await screen.findByText('映射已保存');
  expect(order).toEqual(['name', '2', '1']);
  view.unmount();
  openPage('?tab=change-labels');
  await screen.findByText('调整排序');
  expect(keys()).toEqual(order);
});

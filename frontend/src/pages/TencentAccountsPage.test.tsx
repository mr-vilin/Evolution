import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { App, ConfigProvider } from 'antd';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { TencentAccountsPage } from './TencentAccountsPage';
import { request } from '../services/http';

vi.mock('../services/http', async original => ({ ...await original<typeof import('../services/http')>(), request: vi.fn() }));
beforeEach(() => {
  vi.mocked(request).mockImplementation(async (path, options) => {
    if (options?.method === 'POST') return {data:{id:'1',uin:'10001',alias:'主账号',secret_id_masked:'synt****c-id',secret_key_masked:'synt****-key',is_enabled:true,verification_status:'verified'},meta:{}};
    return {data:[],meta:{}};
  });
});
describe('腾讯云账号接入', () => {
  it('用主账号ID 和完整凭据验证并登记', async () => {
    render(<App><TencentAccountsPage /></App>);
    fireEvent.click(await screen.findByRole('button',{name:'登记账号'}));
    fireEvent.change(screen.getByLabelText('主账号ID'), {target:{value:'10001'}});
    fireEvent.change(screen.getByLabelText('昵称'), {target:{value:'主账号'}});
    fireEvent.change(screen.getByLabelText('Secret ID'), {target:{value:'synthetic-id'}});
    fireEvent.change(screen.getByLabelText('Secret Key'), {target:{value:'synthetic-key'}});
    fireEvent.click(screen.getByRole('button',{name:'验证并登记'}));
    await waitFor(() => expect(request).toHaveBeenCalledWith('/admin/api/tencent/accounts', {method:'POST', body:{uin:'10001',alias:'主账号',secret_id:'synthetic-id',secret_key:'synthetic-key'}}));
    expect(screen.queryByLabelText('SecretKey')).toBeNull();
    expect(screen.queryByRole('textbox',{name:/JSON/})).toBeNull();
  });
});

it('已登记账号可在列表内打开实时余额弹窗并刷新', async () => {
  const account = {id:'42',uin:'10001',alias:'主账号',secret_id_masked:'synt****c-id',secret_key_masked:'synt****-key',is_enabled:true,verification_status:'verified'};
  let amount = '120.005';
  vi.mocked(request).mockImplementation(async path => ({data:path === '/admin/api/tencent/accounts' ? [account] : {
    account_id:account.id,uin:account.uin,alias:account.alias,queried_at:'2026-11-17T03:04:05Z',
    amounts:{real_balance:amount,cash_account_balance:amount,credit_amount:'200.00'},
  },meta:{}}));
  render(<ConfigProvider theme={{token:{motion:false}}}><App><TencentAccountsPage /></App></ConfigProvider>);
  await screen.findByText('主账号');
  expect(screen.getByText('synt****c-id')).not.toBeNull();
  expect(screen.getByText('synt****-key')).not.toBeNull();
  fireEvent.click(screen.getByLabelText('实时余额'));
  const modalTitle = await screen.findByText('真实可用余额');
  const dialog = within(modalTitle.closest('[role=dialog]')!);
  expect(await dialog.findByText('真实可用余额')).not.toBeNull();
  expect(dialog.getByText('现金账户余额')).not.toBeNull();
  expect(dialog.getByText('信用额度')).not.toBeNull();
  expect(dialog.getByText(/2026-11-17 11:04:05/)).not.toBeNull();

  amount = '300.00';
  fireEvent.click(dialog.getByText('刷新余额'));
  expect(await dialog.findAllByText('300.00')).toHaveLength(2);
  fireEvent.click(dialog.getByText(/关\s*闭/).closest('button')!);
  await waitFor(() => expect(screen.queryByText('真实可用余额')).toBeNull(), {timeout:5000});
  expect(screen.getByText('主账号')).not.toBeNull();
  amount = '500.00';
  fireEvent.click(screen.getByLabelText('实时余额'));
  const reopened = within((await screen.findByText('真实可用余额')).closest('[role=dialog]')!);
  expect(await reopened.findAllByText('500.00')).toHaveLength(2);
});

it('账号资料先显示，余额按账号独立加载，失败后只重试对应账号', async () => {
  const accountsPath = '/admin/api/tencent/accounts';
  const firstPath = `${accountsPath}/42/balance`;
  const secondPath = `${accountsPath}/43/balance`;
  const first = {id:'42',uin:'10001',alias:'生产账号',is_enabled:true,verification_status:'verified'};
  const second = {id:'43',uin:'10002',alias:'测试账号',is_enabled:true,verification_status:'verified'};
  const disabled = {id:'44',uin:'10003',alias:'停用账号',is_enabled:false,verification_status:'verified'};
  const result = (account: typeof first, amount: string) => ({
    data:{account_id:account.id,uin:account.uin,amounts:{real_balance:amount}},meta:{},
  });
  function deferBalance() {
    let resolve!: (value: ReturnType<typeof result>) => void;
    const response = new Promise<ReturnType<typeof result>>(done => {resolve=done;});
    return {response,resolve};
  }
  const firstBalance = deferBalance();
  const secondBalance = deferBalance();
  const retryBalance = deferBalance();
  let firstQueries = 0;

  vi.mocked(request).mockClear().mockImplementation(async path => {
    if (path === accountsPath) return {data:[first,second,disabled],meta:{}};
    if (path === firstPath) return firstQueries++ === 0 ? firstBalance.response : retryBalance.response;
    if (path === secondPath) return secondBalance.response;
    throw new Error('Unexpected balance request');
  });

  render(<App><TencentAccountsPage /></App>);
  const production = within((await screen.findByText(first.alias)).closest('td')!);
  const testAlias = screen.getByText(second.alias);
  const test = within(testAlias.closest('td')!);
  const stopped = within(screen.getByText(disabled.alias).closest('td')!);
  expect(screen.queryByRole('columnheader',{name:'余额'})).toBeNull();
  expect(production.getByLabelText('正在获取余额（10001）')).not.toBeNull();
  expect(test.getByLabelText('正在获取余额（10002）')).not.toBeNull();
  expect(stopped.getByText('-')).not.toBeNull();

  await act(async () => secondBalance.resolve(result(second, '0.00')));
  const amount = test.getByText('0.00 元');
  expect(testAlias.nextElementSibling?.contains(amount)).toBe(true);
  expect(amount.style.color).toBe('var(--app-accent)');
  expect(production.getByLabelText('正在获取余额（10001）')).not.toBeNull();

  await act(async () => firstBalance.resolve(result(second, '999.00')));
  expect(production.getByText('余额获取失败')).not.toBeNull();
  expect(screen.queryByText('999.00 元')).toBeNull();
  fireEvent.click(production.getByLabelText('重试余额查询（10001）'));
  expect(production.getByLabelText('正在获取余额（10001）')).not.toBeNull();
  expect(test.getByText('0.00 元')).not.toBeNull();

  const preciseAmount = '90071992547409.9112345678';
  await act(async () => retryBalance.resolve(result(first, preciseAmount)));
  expect(production.getByText(`${preciseAmount} 元`)).not.toBeNull();
  expect(vi.mocked(request).mock.calls.map(([path]) => path)).toEqual([accountsPath,firstPath,secondPath,firstPath]);
});

it('维护别名时固定主账号ID，并以当前维护修订保存，不轮换凭据', async () => {
  const account = {id:'42',uin:'10001',alias:'原别名',secret_id_masked:'synt****c-id',secret_key_masked:'synt****-key',revision:3,credential_revision:2,is_enabled:true,verification_status:'verified'};
  vi.mocked(request).mockImplementation(async (path, options) => {
    if (options?.method === 'PATCH') return {data:{...account,alias:'新别名',revision:4},meta:{}};
    return {data:[account],meta:{}};
  });
  render(<App><TencentAccountsPage /></App>);
  await screen.findByText('原别名');
  fireEvent.click(screen.getByLabelText('维护账号'));
  expect(screen.getByLabelText('主账号ID').getAttribute('readonly')).not.toBeNull();
  fireEvent.change(screen.getByLabelText('昵称'), {target:{value:'新别名'}});
  fireEvent.click(screen.getByRole('button',{name:'保存维护'}));
  await waitFor(() => expect(request).toHaveBeenCalledWith('/admin/api/tencent/accounts/42', {method:'PATCH',body:{revision:3,alias:'新别名'}}));
});

it('时间按完整数据排序后分页，保留同值顺序、缺失置底及刷新排序', async () => {
  const rows=Array.from({length:22},(_,i)=>({id:String(i+1),uin:String(10000+i),alias:`排序账号${i}`,secret_id_masked:'synt****c-id',secret_key_masked:'synt****-key',is_enabled:true,verification_status:'verified',
    verified_at:i===0?null:i<3?'2026-11-17T00:00:01Z':`2026-11-${String(16-i%12).padStart(2,'0')}T00:00:00Z`,create_time:`2026-10-${String(i+1).padStart(2,'0')}T00:00:00Z`}));
  vi.mocked(request).mockImplementation(async path=>({data:path==='/admin/api/tencent/accounts'?rows:[],meta:{}}));
  const {container}=render(<App><TencentAccountsPage /></App>);
  await screen.findByText('排序账号0');
  const names=()=>Array.from(container.querySelectorAll('.ant-table-tbody tr[data-row-key]')).map(row=>row.getAttribute('data-row-key'));
  fireEvent.click(screen.getByRole('columnheader',{name:/验证时间/}));
  expect(names()).toHaveLength(20);expect(names()).not.toContain('1');
  fireEvent.click(screen.getByRole('columnheader',{name:/验证时间/}));
  expect(names().slice(0,2)).toEqual(['2','3']);expect(names()).not.toContain('1');
  fireEvent.click(screen.getByRole('button',{name:'刷新'}));
  await waitFor(()=>expect(names().slice(0,2)).toEqual(['2','3']));
  fireEvent.click(screen.getByRole('columnheader',{name:/登记时间/}));
  expect(names()[0]).toBe('1');
  expect(screen.getAllByText('2026-11-17 08:00:01')).toHaveLength(2);
});

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { App } from 'antd';
import { expect, it, vi } from 'vitest';
import { request } from '../services/http';
import JdAuthorizationsPage from './JdAuthorizationsPage';

vi.mock('../services/http', async original => ({...await original<typeof import('../services/http')>(),request:vi.fn()}));

it('授权到期自动变更状态，单份授权历史可切回全部', async () => {
  const start = Date.now();
  vi.useFakeTimers({toFake:['Date','setTimeout','clearTimeout']});
  vi.setSystemTime(start);
  try {
    vi.mocked(request).mockImplementation(async path => {
      if (path.includes('authorizations')) return {data:[{appkey:'应用 A',vender_id:'360',scope:'scopeA',
        created_ms:start,expires_ms:start+5000,masked_token:'••••••••'}],meta:{total:1}};
      return {data:[{id:'1',appkey:'应用 A',vender_id:'360',position:1,result:'duplicate',received_ms:start,created_ms:start}],meta:{total:1}};
    });
    await act(async () => {render(<App><JdAuthorizationsPage /></App>);});
    expect(screen.getByText('有效')).toBeTruthy();
    await act(async () => {await vi.advanceTimersByTimeAsync(5001);});
    expect(screen.getByText('已过期')).toBeTruthy();
    await act(async () => {fireEvent.click(screen.getByRole('button',{name:'查看推送历史'}));});
    expect(screen.getByText('重复推送')).toBeTruthy();
    expect(vi.mocked(request).mock.calls.at(-1)?.[0]).toContain('scope=scopeA');
    await act(async () => {fireEvent.click(screen.getByRole('button',{name:'查看全部'}));});
    expect(vi.mocked(request).mock.calls.at(-1)?.[0]).toBe('/admin/api/jd/history?page=1');
  } finally {
    vi.useRealTimers();
  }
});


it('按列展示并按需读取 token，关闭后清除明文，历史空值统一显示短横线', async () => {
  const seen: string[] = [];
  vi.mocked(request).mockImplementation(async path => {
    seen.push(path);
    if (path.endsWith('/token')) return {data:{token:'test-view-only'}, meta:{}};
    if (path.includes('/history')) return {data:[{
      id:'1', appkey:null, vender_id:'  ', result:'failed', reason:'', created_ms:0, expires_ms:null,
    }], meta:{total:1}};
    return {data:[{scope:'scopeA', appkey:'A', vender_id:'360', masked_token:'••••••••',
      created_ms:0, expires_ms:1}], meta:{total:1}};
  });
  render(<App><JdAuthorizationsPage /></App>);
  const view = await screen.findByRole('button', {name:'查看 token'});
  const headings = () => screen.getAllByRole('columnheader').map(cell => cell.textContent);
  expect(headings()).toEqual(['应用ID','商家编号','token','状态','创建时间','到期时间','操作']);
  expect(seen.some(path => path.endsWith('/token'))).toBe(false);
  fireEvent.click(view);
  expect(await screen.findByText('test-view-only')).toBeTruthy();
  expect(seen.at(-1)).toBe('/admin/api/jd/authorizations/scopeA/token');
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name:'关闭'}));
  expect(screen.queryByText('test-view-only')).toBeNull();
  fireEvent.click(screen.getByRole('tab',{name:'推送历史'}));
  await screen.findByText('接收失败');
  expect(headings()).toEqual(['应用ID','商家编号','处理结果','失败原因','创建时间','到期时间']);
  const row = screen.getByText('接收失败').closest('tr')!;
  expect(within(row).getAllByRole('cell').map(cell => cell.textContent)).toEqual(
    ['-', '-', '接收失败', '-', '1970-01-01 08:00:00', '-']);
});

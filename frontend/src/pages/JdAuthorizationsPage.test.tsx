import { act, fireEvent, render, screen } from '@testing-library/react';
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

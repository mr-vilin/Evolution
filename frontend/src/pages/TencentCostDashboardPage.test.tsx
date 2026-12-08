import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { App } from 'antd';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { TencentCostDashboardPage } from './TencentCostDashboardPage';
import { TencentCostPage } from './TencentCostPage';

beforeEach(() => vi.setSystemTime(new Date('2026-10-08T04:00:00Z')));
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); sessionStorage.clear(); });
const data = {account:{id:'1',uin:'10001',alias:'主账号'},start_month:'2026-08',end_month:'2026-10',currency:'CNY',
  known_total:'12.34567890',complete_total:null,coverage_complete:false,
  metrics:{year:{total:'12.34567890',monthly_average:'0.00000000',yoy:{value:null,reason:'incomplete_coverage'}},
    last_month:{total:null,daily_average:null,mom:{value:null,reason:'incomplete_coverage'},yoy:{value:null,reason:'incomplete_coverage'},
      daily_average_mom:{value:null,reason:'incomplete_coverage'}},
    current_month:{total:null,daily_average:null,covered_through:null,covered_days:0,missing_days:7,
      daily_average_mom:{value:null,reason:'incomplete_coverage'}},
    product_count:{count:null,has_unidentified:false,mom:{value:null,reason:'incomplete_coverage'},yoy:{value:null,reason:'incomplete_coverage'}}},
  months:[{month:'2026-08',total:'0.00000000',status:'complete',coverage_complete:true,latest_success_at:'2026-11-01T00:00:00Z',mom:{value:null,reason:'incomplete_coverage'},yoy:{value:null,reason:'incomplete_coverage'}},
    {month:'2026-09',total:'12.34567890',status:'failed_retained',coverage_complete:true,latest_success_at:'2026-11-01T00:00:00Z',mom:{value:null,reason:'zero_denominator'},yoy:{value:null,reason:'incomplete_coverage'}},
    {month:'2026-10',total:null,status:'missing',coverage_complete:false,latest_success_at:null,mom:{value:null,reason:'incomplete_coverage'},yoy:{value:null,reason:'incomplete_coverage'}}],
  products:Array.from({length:12},(_,i)=>({key:String(i),source_name:`产品${i}`,business_code:`code${i}`,mapping_status:'mapped',total:'1.02880657',amounts:{'2026-08':'0.00000000','2026-09':'1.02880657','2026-10':null}}))};

it('确认切换账号后，数据采集页使用同一账号查询账月覆盖', async () => {
  const accounts = [
    {id:'1', alias:'主账号', uin:'10001', is_enabled:true},
    {id:'2', alias:'第二账号', uin:'10002', is_enabled:true},
  ];
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path);
    const payload = path.endsWith('/accounts') ? accounts : path.includes('cost-jobs') ? [] :
      path.endsWith('cost-config') ? {is_enabled:true, reconcile_day:3} : data;
    return new Response(JSON.stringify({data:payload,meta:{}}));
  }));
  const dashboard = render(<App><TencentCostDashboardPage /></App>);
  fireEvent.click(await screen.findByRole('button',{name:'切换账号'}));
  fireEvent.click(await screen.findByRole('radio',{name:/第二账号/}));
  fireEvent.click(screen.getByRole('button',{name:/确\s*定/}));
  await waitFor(() => expect(paths.some(path=>path.includes('/accounts/2/cost-dashboard'))).toBe(true));
  dashboard.unmount();
  render(<App><TencentCostPage /></App>);
  expect(await screen.findByText(/账号：第二账号/)).toBeVisible();
  expect(await screen.findByText('账月覆盖与比较')).toBeVisible();
  expect(paths.some(path=>path.includes('/accounts/2/cost-dashboard') && path.includes('view=coverage'))).toBe(true);
});

it('呈现数字指标、柱形图缺口和有效零，全量产品搜索及刷新保留条件', async () => {
  const paths:string[]=[];
  vi.stubGlobal('fetch',vi.fn(async (path:string) => {paths.push(path); return new Response(JSON.stringify({data:path.endsWith('/accounts') ? [{id:'1',alias:'主账号',uin:'10001',is_enabled:true}] : data,meta:{}}));}));
  render(<App><TencentCostDashboardPage /></App>);
  const metrics = within(await screen.findByRole('region',{name:'费用指标'}));
  expect(await metrics.findByText('¥12.34')).toBeVisible();
  expect(metrics.getByText('待完整采集')).toBeVisible();
  const chart = within(await screen.findByRole('region',{name:'月度费用柱形图'}));
  expect(chart.getByText('有缺口')).toBeVisible();
  expect(chart.getByText('0')).toBeVisible();
  expect(chart.getByText('2026-12')).toBeVisible();
  expect(chart.getAllByText('未到期').length).toBeGreaterThanOrEqual(2);
  expect(screen.queryByText('账月覆盖与比较')).toBeNull();
  expect(screen.getAllByText('0.00000000').length).toBeGreaterThan(0);
  fireEvent.change(screen.getByLabelText('搜索费用产品'),{target:{value:'产品11'}});
  expect(await screen.findByText('产品11')).toBeVisible();
  expect(screen.queryByText('产品0')).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'刷新看板'}));
  await waitFor(() => expect(paths.filter(path=>path.includes('cost-dashboard')).length).toBe(2));
  expect(await screen.findByLabelText('搜索费用产品')).toHaveValue('产品11');
  expect(screen.getByRole('button',{name:'导出全部产品'})).toBeEnabled();
  expect(paths.every(path=>!path.includes('/balance')&&!path.includes('cost-jobs'))).toBe(true);
});

it('按产品筛选时柱顶合计包含净退款，未识别组独立，产品明细仍完整', async () => {
  const productData = {...data, products:[
    {key:'code:compute', source_name:'云服务器', business_code:'compute', mapping_status:'mapped',
      total:'13.00000000', amounts:{'2026-09':'13.00000000'}},
    {key:'period:2:row:1', source_name:'退款原始名称', business_code:null, mapping_status:'unmapped',
      total:'-2.00000000', amounts:{'2026-09':'-2.00000000'}},
  ]};
  vi.stubGlobal('fetch',vi.fn(async (path:string) => new Response(JSON.stringify({data:path.endsWith('/accounts')
    ? [{id:'1',alias:'主账号',uin:'10001',is_enabled:true}] : productData,meta:{}}))));
  render(<App><TencentCostDashboardPage /></App>);
  fireEvent.click(await screen.findByText('按产品'));
  const chart = within(await screen.findByRole('region',{name:'月度费用柱形图'}));
  expect(chart.getByText('¥11.00')).toBeVisible();
  const unidentified = screen.getByRole('checkbox',{name:'未识别产品'});
  fireEvent.click(unidentified);
  expect(chart.getByText('¥13.00')).toBeVisible();
  expect(chart.queryByRole('button',{name:/未识别产品/})).toBeNull();
  expect(screen.getByText('退款原始名称')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'取消全选'}));
  expect(screen.getByText('未选择产品')).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:/^全\s*选$/}));
  expect(chart.getByRole('button',{name:/未识别产品 −¥2.00/})).toBeVisible();
});

it('查询失败显示重试并隐藏旧结果，导出不可用', async () => {
  let fail=false;
  vi.stubGlobal('fetch',vi.fn(async (path:string) => {
    if(path.endsWith('/accounts')) return new Response(JSON.stringify({data:[{id:'1',alias:'主账号',uin:'10001',is_enabled:true}],meta:{}}));
    return fail ? new Response(JSON.stringify({error:{code:'FAILED',message:'费用读取失败'}}),{status:503}) : new Response(JSON.stringify({data,meta:{}}));
  }));
  render(<App><TencentCostDashboardPage /></App>);
  const metrics = within(await screen.findByRole('region',{name:'费用指标'}));
  expect(await metrics.findByText('¥12.34')).toBeVisible();
  fail=true; fireEvent.click(screen.getByRole('button',{name:'刷新看板'}));
  expect(await screen.findByText('费用读取失败')).toBeVisible();
  expect(metrics.queryByText('¥12.34')).toBeNull();
  expect(screen.getByRole('button',{name:'导出全部产品'})).toBeDisabled();
});

it('金额按完整十进制精确三态排序，空值始终置底并切换单列', async () => {
  const sortedData={...data,products:[
    {key:'a',source_name:'高额甲',business_code:'a',mapping_status:'mapped',total:'9007199254740992.00000002',amounts:{'2026-08':null}},
    {key:'b',source_name:'高额乙',business_code:'b',mapping_status:'mapped',total:'9007199254740992.00000001',amounts:{'2026-08':'0.00000000'}},
    {key:'c',source_name:'负费用',business_code:'c',mapping_status:'mapped',total:'-0.00000001',amounts:{'2026-08':'-0.00000001'}},
  ]};
  vi.stubGlobal('fetch',vi.fn(async (path:string)=>new Response(JSON.stringify({data:path.endsWith('/accounts')?[{id:'1',alias:'主账号',uin:'10001',is_enabled:true}]:sortedData,meta:{}}))));
  render(<App><TencentCostDashboardPage /></App>);
  await screen.findByText('高额甲', {}, {timeout:5000});
  const title=screen.getByText('全部产品月度费用');
  const card=title.closest('.ant-card')!;
  const names=()=>Array.from(card.querySelectorAll('.ant-table-tbody tr[data-row-key]')).map(row=>row.textContent!.match(/高额甲|高额乙|负费用/)?.[0]);
  const clickColumn = (name: string | RegExp) => fireEvent.click(within(card as HTMLElement).getByRole('columnheader',{name}));
  clickColumn(/已采集小计/);
  await waitFor(() => expect(names()).toEqual(['负费用','高额乙','高额甲']));
  clickColumn(/已采集小计/);
  await waitFor(() => expect(names()).toEqual(['高额甲','高额乙','负费用']));
  clickColumn(/已采集小计/);
  await waitFor(() => expect(names()).toEqual(['高额甲','高额乙','负费用']));
  clickColumn('2026-08');
  await waitFor(() => expect(names()).toEqual(['负费用','高额乙','高额甲']));
  clickColumn('2026-08');
  await waitFor(() => expect(names()).toEqual(['高额乙','负费用','高额甲']));
});

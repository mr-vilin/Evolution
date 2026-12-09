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
  const card = screen.getByText('全部产品月度费用').closest<HTMLElement>('.ant-card')!;
  const table = within(card);
  const header = within(card.querySelector<HTMLElement>('.ant-card-head')!);
  expect(header.getByRole('button',{name:'导出全部产品'})).toBeVisible();
  expect(table.queryByText(/BusinessCode|产品映射/)).toBeNull();
  expect(table.getAllByText('¥0.00').length).toBeGreaterThan(0);
  expect(card.querySelector('.ant-table-body')).toBeNull();
  fireEvent.change(header.getByLabelText('搜索费用产品'),{target:{value:'产品11'}});
  expect(await table.findByText('产品11')).toBeVisible();
  expect(table.queryByText('产品0')).toBeNull();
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

it('按月聚合所选小额产品，柱形图悬浮信息分行且表格环比有标签', async () => {
  const comparisons = {'2026-09':{yoy:{value:'12',reason:null}, mom:{value:'-11',reason:null}}};
  const productData = {...data, months:data.months.map(month => month.month === '2026-09'
    ? {...month,status:'complete',reconciliation_status:'reconciled'} : month), metrics:{...data.metrics,
    year:{...data.metrics.year, yoy:{value:'12', reason:null}},
    last_month:{...data.metrics.last_month, yoy:{value:'-11', reason:null}},
    current_month:{...data.metrics.current_month, covered_through:'2026-10-07', missing_days:4},
    product_count:{...data.metrics.product_count,
      top_products:[{name:'主要服务',share:'91.000000'}, {name:'小额甲',share:'5.000000'}, {name:'小额乙',share:'4.000000'}]},
  }, products:[
    ['主要服务','84.32100000','90.00000000'], ['小额甲','6.67900000','10.00000000'],
    ['小额乙','5.00000000','0.00000000'], ['小额丙','4.00000000','0.00000000'],
  ].map(([source_name, total, august], index) => ({key:String(index), source_name, business_code:String(index),
    mapping_status:'mapped', total, comparisons, amounts:{'2026-08':august,'2026-09':total}})),
  };
  vi.stubGlobal('fetch', vi.fn(async (path:string) => new Response(JSON.stringify({data:path.endsWith('/accounts')
    ? [{id:'1',alias:'主账号',uin:'10001',is_enabled:true}] : productData,meta:{}}))));
  render(<App><TencentCostDashboardPage /></App>);
  const metrics = within(await screen.findByRole('region',{name:'费用指标'}));
  expect(await metrics.findByText('↑ 12%')).toHaveClass('ant-tag-error');
  expect(metrics.getByText('↓ 11%')).toHaveClass('ant-tag-success');
  expect(metrics.getByText('截至 2026-10-07（缺4天）')).toBeVisible();
  expect(metrics.getByRole('list',{name:'上月费用前三产品'})).toHaveTextContent('主要服务 91%小额甲 5%小额乙 4%');
  const chart = within(await screen.findByRole('region',{name:'月度费用柱形图'}));
  expect(chart.getByRole('button',{name:/总额/}).style.background).toBe('var(--app-auxiliary)');
  fireEvent.click(screen.getByText('按产品'));
  expect(chart.getByRole('button',{name:'2026-09 其他 ¥9.00'})).toBeVisible();
  expect(chart.getByRole('button',{name:'2026-08 其他 ¥10.00'})).toBeVisible();
  const main = chart.getByRole('button',{name:'2026-09 主要服务 ¥84.32'});
  fireEvent.focus(main);
  const tooltip = await screen.findByRole('tooltip');
  const tooltipLines = within(tooltip).getByText('同比 ↑ 12%').parentElement!.children;
  expect(Array.from(tooltipLines, line => line.textContent)).toEqual([
    '主要服务','金额 ¥84.32','占比 84.32%','同比 ↑ 12%','环比 ↓ 11%',
  ]);
  expect(tooltip.querySelector('.ant-tag')).toBeNull();
  fireEvent.blur(main);
  const other = chart.getByRole('button',{name:'2026-09 其他 ¥9.00'});
  fireEvent.focus(other);
  const otherShare = await screen.findByText('占比 9%');
  expect(Array.from(otherShare.parentElement!.children, line => line.textContent)).toEqual(['其他','金额 ¥9.00','占比 9%']);
  const detail = within(screen.getByText('全部产品月度费用').closest<HTMLElement>('.ant-card')!);
  const monthlyCell = detail.getByText('主要服务').closest('tr')?.querySelector('.tencent-cost-table-cell .ant-tag-success');
  expect(monthlyCell).toHaveTextContent('↓ 11%');
  expect(monthlyCell?.parentElement).not.toHaveTextContent('环比');
  fireEvent.click(screen.getByRole('checkbox',{name:'主要服务'}));
  expect(chart.queryByRole('button',{name:/其他/})).toBeNull();
  expect(chart.getByRole('button',{name:'2026-09 小额乙 ¥5.00'})).toBeVisible();
  expect(chart.getByText('¥15.67')).toBeVisible();
});

it('明细展示未核对的整月费用并区分缺口和未来账月，独立年度拥有自己的查询范围', async () => {
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path:string) => {
    paths.push(path);
    return new Response(JSON.stringify({data:path.endsWith('/accounts')
      ? [{id:'1',alias:'主账号',uin:'10001',is_enabled:true}]
      : path.includes('start_month=2025-01') ? {...data,months:[]} : {
        ...data, months:data.months.map(month => month.month === '2026-09'
          ? {...month, status:'complete', reconciliation_status:'collected'} : month),
        products:data.products.map((product, index) => index === 0
          ? {...product, amounts:{...product.amounts, '2026-10':'4.20000000'}} : product),
      },meta:{}}));
  }));
  render(<App><TencentCostDashboardPage /></App>);
  const table = within((await screen.findByText('全部产品月度费用')).closest<HTMLElement>('.ant-card')!);
  const columnTitle = {selector:'.ant-table-column-title'};
  expect((await table.findAllByText('2026-09（未核对）', columnTitle)).some(header => header.getAttribute('aria-hidden') !== 'true')).toBe(true);
  expect(table.getAllByText('2026-10（有缺口）', columnTitle).length).toBeGreaterThan(0);
  expect(table.getAllByText('2026-11（未统计）', columnTitle).length).toBeGreaterThan(0);
  const row = (await table.findByText('产品0')).closest('tr')!;
  const cells = within(row).getAllByRole('cell');
  expect(cells[8]).toHaveTextContent('¥0.00-');
  expect(within(cells[8]).getByText('-')).toHaveClass('ant-tag');
  expect(cells[9]).toHaveTextContent('¥1.02-');
  expect(cells[10]).toHaveTextContent(/^¥4\.20$/);
  expect(cells[10].querySelector('.ant-tag')).toBeNull();
  expect(cells[11]).toHaveTextContent(/^-$/);
  const missing = within((await table.findByText('产品1')).closest('tr')!).getAllByRole('cell');
  expect(missing[10]).toHaveTextContent(/^-$/);
  fireEvent.click(table.getByText('年度'));
  fireEvent.mouseDown(table.getByRole('combobox',{name:'产品明细年度'}));
  fireEvent.click(await screen.findByText('2025 年'));
  await waitFor(() => expect(paths.some(path => path.includes('start_month=2025-01&end_month=2025-12') && path.includes('view=overview'))).toBe(true));
  expect((await table.findAllByText('2025-12（有缺口）', columnTitle)).length).toBeGreaterThan(0);
  expect(within(screen.getByRole('region',{name:'月度费用柱形图'})).getByText('2026-12')).toBeVisible();
});

it('两个环形图默认使用概览数据，独立月份只切换当前图', async () => {
  const paths: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (path:string) => {
    paths.push(path);
    return new Response(JSON.stringify({data:path.endsWith('/accounts')
      ? [{id:'1',alias:'主账号',uin:'10001',is_enabled:true}] : data,meta:{}}));
  }));
  render(<App><TencentCostDashboardPage /></App>);
  const months = within(await screen.findByRole('region',{name:'月份总额占比'}));
  const products = within(screen.getByRole('region',{name:'产品总额占比'}));
  expect(await months.findByRole('list',{name:'月份总额占比明细'})).toHaveTextContent('2026-09100%¥12.34');
  expect(months.queryByText('月份')).toBeNull();
  expect(products.getByRole('list',{name:'产品总额占比明细'})).toHaveTextContent('产品11');
  expect(paths.filter(path => path.includes('cost-dashboard'))).toHaveLength(1);
  fireEvent.click(products.getByText('月份'));
  await waitFor(() => expect(paths.some(path => path.includes('start_month=2026-10&end_month=2026-10') && !path.includes('view=overview'))).toBe(true));
  expect(months.getByText('2026-01 至 2026-10')).toBeVisible();
  expect(products.queryByText('2026-01 至 2026-10')).toBeNull();
  fireEvent.click(products.getByText('跟随费用概览'));
  expect(products.getByText('2026-01 至 2026-10')).toBeVisible();
});

it('产品环形图在移除负值后聚合尾部 9%，保留超出 10% 预算的下一产品', async () => {
  const productData = {...data, products:[
    ['主要产品','85'], ['单列产品','6'], ['小额产品','5'], ['末尾产品','4'], ['退款产品','-3'],
  ].map(([source_name, total], index) => ({key:String(index), source_name, business_code:String(index),
    mapping_status:'mapped', total, amounts:{}}))};
  vi.stubGlobal('fetch', vi.fn(async (path:string) => new Response(JSON.stringify({data:path.endsWith('/accounts')
    ? [{id:'1',alias:'主账号',uin:'10001',is_enabled:true}] : productData, meta:{}}))));
  render(<App><TencentCostDashboardPage /></App>);
  const legend = within(await screen.findByRole('list',{name:'产品总额占比明细'}));
  expect(legend.getAllByRole('listitem').map(item => item.textContent)).toEqual([
    '主要产品85%¥85.00', '单列产品6%¥6.00', '其他9%¥9.00',
  ]);
  fireEvent.focus(screen.getByRole('button',{name:'其他 9% ¥9.00'}));
  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toHaveTextContent('其他占比 9%金额 ¥9.00');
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
  const title=await screen.findByText('全部产品月度费用', {}, {timeout:5000});
  const card=title.closest('.ant-card')!;
  await within(card as HTMLElement).findByText('高额甲', {}, {timeout:5000});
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

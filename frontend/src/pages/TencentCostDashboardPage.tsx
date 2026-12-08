import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Input, Segmented, Select, Space, Tag } from 'antd';
import type { TableColumnsType } from 'antd';
import { DownloadOutlined, ReloadOutlined } from '@ant-design/icons';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { useTencentSort, decimalValue } from '../components/tencentPresentation';
import { TencentCostTableCard } from '../components/TencentCostTableCard';
import { TencentCostChart } from '../components/TencentCostChart';
import { TencentCostMetrics } from '../components/TencentCostMetrics';
import { TencentCostMonthRange, type CostMonthRange } from '../components/TencentCostMonthRange';
import { currentCostMonth, type CostDashboard, type CostProduct } from '../components/tencentCostDashboard';
import { useTencentCostAccount } from '../components/useTencentCostAccount';
import { query, requestFile } from '../services/http';
import { useResource } from '../services/useResource';
import type { TencentAccount } from './TencentAccountsPage';

function DashboardPanel({account}: {account:TencentAccount}) {
  const current = currentCostMonth();
  const [year, setYear] = useState(current.year());
  const [period, setPeriod] = useState<'year' | 'custom'>('year');
  const [custom, setCustom] = useState<CostMonthRange>(() => [current.startOf('year'), current]);
  const [mode, setMode] = useState<'total' | 'product'>('total');
  const [currency, setCurrency] = useState('CNY');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const exportController = useRef<AbortController | null>(null);
  const yearStart = current.year(year).startOf('year');
  const start = (period === 'year' ? yearStart : custom[0]).format('YYYY-MM');
  const end = (period === 'year' ? (year === current.year() ? current : yearStart.endOf('year')) : custom[1]).format('YYYY-MM');
  const chartMonths = period === 'year'
    ? Array.from({length:12}, (_, month) => yearStart.add(month, 'month').format('YYYY-MM'))
    : Array.from({length:custom[1].diff(custom[0], 'month') + 1}, (_, month) => custom[0].add(month, 'month').format('YYYY-MM'));
  const filters = {start_month:start, end_month:end, currency};
  const params = query(filters);
  const base = `/admin/api/tencent/accounts/${account.id}`;
  const result = useResource<CostDashboard>(`${base}/cost-dashboard${query({...filters, view:'overview'})}`);
  const data = result.data;
  const yearOptions = Array.from({length:current.year() - 1970 + 1}, (_, index) => {
    const value = current.year() - index;
    return {value, label:`${value} 年`};
  });

  useEffect(() => {
    setPage(1);
    setExportError(null);
    setExporting(false);
    return () => exportController.current?.abort();
  }, [params]);

  async function download() {
    const controller = new AbortController();
    exportController.current = controller;
    setExporting(true);
    setExportError(null);
    try {
      const file = await requestFile(`${base}/cost-export${params}`, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(file);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `tencent-cost-${account.uin}-${start}-${end}.csv`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      if (!controller.signal.aborted) setExportError(error instanceof Error ? error.message : '导出失败，请重试');
    } finally {
      if (!controller.signal.aborted) setExporting(false);
    }
  }

  const sort = useTencentSort<CostProduct>({total:row => decimalValue(row.total),
    ...Object.fromEntries((data?.months ?? []).map(({month}) => [month, (row:CostProduct) => decimalValue(row.amounts[month])])),
  }, () => setPage(1));
  const rows = sort.rows((data?.products ?? []).filter(row =>
    `${row.source_name} ${row.business_code ?? ''}`.toLocaleLowerCase().includes(search.toLocaleLowerCase())));
  const columns: TableColumnsType<CostProduct> = [
    {key:'name', title:'产品名称', dataIndex:'source_name', fixed:'left', width:200, ellipsis:true},
    {key:'code', title:'产品编码（BusinessCode）', dataIndex:'business_code', width:200, render:value => value || '-'},
    {key:'mapping', title:'产品映射', dataIndex:'mapping_status', width:120, render:value =>
      <Tag color={value === 'mapped' ? 'success' : 'warning'}>
        {value === 'mapped' ? '已映射' : value === 'ambiguous' ? '同名歧义' : '未映射'}
      </Tag>},
    ...(data?.months ?? []).map(({month}) => ({key:month, ...sort.column(month), title:month, width:170, align:'right' as const,
      render:(_:unknown, row:CostProduct) => row.amounts[month] ?? '-'})),
    {key:'total', ...sort.column('total'), title:'已采集小计（元）', dataIndex:'total', align:'right', width:180},
  ];

  return <Space orientation="vertical" size={24} style={{width:'100%'}}>
    <TencentCostMetrics metrics={data?.metrics} currency={currency} />
    <Card title="费用概览">
      <div className="tencent-cost-overview-controls">
        <Segmented aria-label="费用概览维度" value={mode} onChange={setMode}
          options={[{value:'total',label:'按总额'}, {value:'product',label:'按产品'}]} />
        <Space wrap>
          <Segmented aria-label="时间范围" value={period} onChange={setPeriod}
            options={[{value:'year',label:'全年'}, {value:'custom',label:'自定义时间段'}]} />
          {period === 'year'
            ? <Select aria-label="年度" value={year} onChange={setYear} options={yearOptions} style={{width:110}} />
            : <TencentCostMonthRange value={custom} onChange={setCustom} max={current} />}
          <Select aria-label="币种" value={currency} onChange={setCurrency}
            options={['CNY', 'USD', 'HKD'].map(value => ({value,label:value}))} style={{width:92}} />
          <Button aria-label="刷新看板" icon={<ReloadOutlined />} onClick={result.reload}>刷新</Button>
        </Space>
      </div>
      <ResourceState {...result}>{data &&
        <TencentCostChart key={params} mode={mode} months={chartMonths} data={data.months} products={data.products} currency={data.currency} />}
      </ResourceState>
    </Card>
    {exportError && <Alert type="error" showIcon title={exportError} />}
    <TencentCostTableCard<CostProduct> title="全部产品月度费用" rowKey="key" columns={columns} dataSource={rows}
      onChange={sort.onChange} loading={result.loading} scroll={{x:700 + (data?.months.length ?? 0) * 170}}
      pagination={{current:Math.min(page, Math.max(1, Math.ceil(rows.length / 10))), pageSize:10, onChange:setPage, showSizeChanger:false}}>
      <Space wrap style={{display:'flex', justifyContent:'flex-end', marginBottom:16}}>
        <Input.Search aria-label="搜索费用产品" placeholder="搜索产品名称或编码" value={search} allowClear
          onChange={event => {setSearch(event.target.value); setPage(1);}} />
        <Button aria-label="导出全部产品" icon={<DownloadOutlined />} disabled={!data || result.loading || Boolean(result.error)}
          loading={exporting} onClick={() => void download()}>导出全部产品</Button>
      </Space>
    </TencentCostTableCard>
  </Space>;
}

export function TencentCostDashboardPage() {
  const {accounts, account, subTitle, modal} = useTencentCostAccount();
  return <PageHeader className="tencent-cost-page" area="腾讯云管理" title="费用看板" subTitle={subTitle}>
    {account && !accounts.error ? <DashboardPanel key={account.id} account={account} />
      : <Card><ResourceState {...accounts} empty={!account}>{null}</ResourceState></Card>}
    {modal}
  </PageHeader>;
}
export default TencentCostDashboardPage;

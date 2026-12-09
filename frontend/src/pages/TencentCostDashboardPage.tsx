import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Input, Segmented, Select, Space } from 'antd';
import type { TableColumnsType } from 'antd';
import { DownloadOutlined, ReloadOutlined } from '@ant-design/icons';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { useTencentSort, decimalValue } from '../components/tencentPresentation';
import { ResourceTable } from '../components/ResourceTable';
import { TencentCostChart } from '../components/TencentCostChart';
import { TencentCostDonut } from '../components/TencentCostDonut';
import { TencentCostChangeTag, TencentCostMetrics } from '../components/TencentCostMetrics';
import { TencentCostMonthRange, type CostMonthRange } from '../components/TencentCostMonthRange';
import { costAmount, currentCostMonth, type CostDashboard, type CostProduct } from '../components/tencentCostDashboard';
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
  const [detailPeriod, setDetailPeriod] = useState<'linked' | 'year'>('linked');
  const [detailYear, setDetailYear] = useState<number>();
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
  const detailYearStart = current.year(detailYear ?? Number(end.slice(0, 4))).startOf('year');
  const detailStart = detailPeriod === 'linked' ? start : detailYearStart.format('YYYY-MM');
  const detailEnd = detailPeriod === 'linked' ? end :
    (detailYearStart.year() === current.year() ? current : detailYearStart.endOf('year')).format('YYYY-MM');
  const detailParams = query({start_month:detailStart, end_month:detailEnd, currency});
  const matchesOverview = detailParams === params;
  const independentDetail = useResource<CostDashboard>(matchesOverview ? null :
    `${base}/cost-dashboard${query({start_month:detailStart, end_month:detailEnd, currency, view:'overview'})}`);
  const detailResult = matchesOverview ? result : independentDetail;
  const detailData = detailResult.data;
  const detailMonths = detailPeriod === 'linked' ? chartMonths :
    Array.from({length:12}, (_, month) => detailYearStart.add(month, 'month').format('YYYY-MM'));
  const yearOptions = Array.from({length:current.year() - 1970 + 1}, (_, index) => {
    const value = current.year() - index;
    return {value, label:`${value} 年`};
  });

  useEffect(() => {
    setPage(1);
    setExportError(null);
    setExporting(false);
    return () => exportController.current?.abort();
  }, [detailParams]);

  async function download() {
    const controller = new AbortController();
    exportController.current = controller;
    setExporting(true);
    setExportError(null);
    try {
      const file = await requestFile(`${base}/cost-export${detailParams}`, controller.signal);
      if (controller.signal.aborted) return;
      const url = URL.createObjectURL(file);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = `tencent-cost-${account.uin}-${detailStart}-${detailEnd}.csv`;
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

  const bills = new Map(detailData?.months.map(bill => [bill.month, bill]));
  const currentMonth = current.format('YYYY-MM');
  const tableMonths = detailData ? detailMonths.map(month => {
    const bill = bills.get(month);
    const complete = month <= currentMonth && Boolean(bill?.coverage_complete && bill.source_granularity !== 'day');
    return {month, complete, suffix:month > currentMonth ? '（未统计）' :
      !complete ? '（有缺口）' : bill?.reconciliation_status === 'collected' ? '（已采集）' : ''};
  }) : [];
  const sort = useTencentSort<CostProduct>({total:row => decimalValue(row.total),
    ...Object.fromEntries(tableMonths.map(({month, complete}) =>
      [month, (row:CostProduct) => complete ? decimalValue(row.amounts[month]) : 0n])),
  }, () => setPage(1));
  const rows = sort.rows((detailData?.products ?? []).filter(row =>
    row.source_name.toLocaleLowerCase().includes(search.toLocaleLowerCase())));
  const columns: TableColumnsType<CostProduct> = [
    {key:'name', title:'产品名称', dataIndex:'source_name', fixed:'left', width:200, ellipsis:true},
    ...tableMonths.map(({month, suffix, complete}) => ({key:month, ...sort.column(month), title:month + suffix, width:184, align:'right' as const,
      render:(_:unknown, row:CostProduct) => <div className="tencent-cost-table-cell">
        <span>{costAmount(complete ? row.amounts[month] : 0n, currency)}</span>
        {complete && <TencentCostChangeTag value={row.comparisons?.[month]?.mom} />}
      </div>})),
    {key:'total', ...sort.column('total'), title:'已采集小计（元）', dataIndex:'total', align:'right', width:180,
      render:value => costAmount(value, currency)},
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
          <Button aria-label="刷新看板" icon={<ReloadOutlined />} onClick={() => {
            result.reload();
            if (!matchesOverview) independentDetail.reload();
          }}>刷新</Button>
        </Space>
      </div>
      <ResourceState {...result}>{data &&
        <TencentCostChart key={params} mode={mode} months={chartMonths} data={data.months} products={data.products} currency={data.currency} />}
      </ResourceState>
    </Card>
    <div className="tencent-cost-donuts">
      <TencentCostDonut dimension="month" base={base} start={start} end={end} current={current} currency={currency}
        yearOptions={yearOptions} overview={result} />
      <TencentCostDonut dimension="product" base={base} start={start} end={end} current={current} currency={currency}
        yearOptions={yearOptions} overview={result} />
    </div>
    {exportError && <Alert type="error" showIcon title={exportError} />}
    <Card className="tencent-cost-detail-card" title="全部产品月度费用" extra={
      <Space wrap>
        <Segmented<'linked' | 'year'> aria-label="产品明细时间范围" value={detailPeriod}
          options={[{value:'linked',label:'跟随费用概览'}, {value:'year',label:'年度'}]}
          onChange={value => {
            if (value === 'year' && detailYear === undefined) setDetailYear(detailYearStart.year());
            setDetailPeriod(value);
          }} />
        {detailPeriod === 'year' && <Select aria-label="产品明细年度" value={detailYearStart.year()}
          onChange={setDetailYear} options={yearOptions} />}
        <Input.Search aria-label="搜索费用产品" placeholder="搜索产品名称" value={search} allowClear
          onChange={event => {setSearch(event.target.value); setPage(1);}} />
        <Button aria-label="导出全部产品" icon={<DownloadOutlined />} disabled={!detailData || detailResult.loading || Boolean(detailResult.error)}
          loading={exporting} onClick={() => void download()}>导出全部产品</Button>
      </Space>
    }>
      {!matchesOverview && detailResult.error && <ResourceState {...detailResult}>{null}</ResourceState>}
      <ResourceTable<CostProduct> rowKey="key" columns={columns} dataSource={rows}
        onChange={sort.onChange} loading={detailResult.loading} scroll={{x:380 + tableMonths.length * 184}}
        pagination={{current:Math.min(page, Math.max(1, Math.ceil(rows.length / 10))), pageSize:10, onChange:setPage, showSizeChanger:false}} />
    </Card>
  </Space>;
}

export function TencentCostDashboardPage() {
  const {accounts, account, subTitle, modal} = useTencentCostAccount();
  return <PageHeader className="tencent-cost-page tencent-cost-dashboard-page" area="腾讯云管理" title="费用看板" subTitle={subTitle}>
    {account && !accounts.error ? <DashboardPanel key={account.id} account={account} />
      : <Card><ResourceState {...accounts} empty={!account}>{null}</ResourceState></Card>}
    {modal}
  </PageHeader>;
}
export default TencentCostDashboardPage;

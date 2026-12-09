import { useState } from 'react';
import { Card, DatePicker, Empty, Segmented, Select, Tooltip } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { ResourceState } from './ResourceState';
import { costAmount, costChartColor, costShare, costTailKeys, type CostDashboard } from './tencentCostDashboard';
import { decimalValue } from './tencentPresentation';
import { query } from '../services/http';
import { useResource } from '../services/useResource';

type Period = 'linked' | 'year' | 'month';
type Slice = {key: string; label: string; value: bigint; color: string};
const unidentifiedKey = 'unidentified';

function costSlices(data: CostDashboard, dimension: 'month' | 'product'): Slice[] {
  if (dimension === 'month') {
    return data.months.flatMap(({month, total}, index) => {
      const value = decimalValue(total);
      return value ? [{key:month, label:month, value, color:costChartColor(index)}] : [];
    });
  }
  let unknown = 0n;
  let index = 0;
  const slices = data.products.flatMap(product => {
    const value = decimalValue(product.total) ?? 0n;
    const identified = product.mapping_status === 'mapped' && product.business_code;
    if (!identified) {
      if (value > 0n) unknown += value;
      return [];
    }
    const color = costChartColor(index++);
    return value > 0n ? [{key:product.key, label:product.source_name, value, color}] : [];
  });
  if (unknown) slices.push({key:unidentifiedKey, label:'未识别产品', value:unknown, color:'var(--app-muted)'});
  const tail = costTailKeys(slices.map(({key, value}) => ({key, amount:value, keepSeparate:key === unidentifiedKey})));
  const visible = slices.filter(slice => !tail.has(slice.key))
    .sort((left, right) => left.value === right.value ? left.key.localeCompare(right.key) : left.value > right.value ? -1 : 1);
  if (tail.size) {
    const value = slices.reduce((sum, slice) => tail.has(slice.key) ? sum + slice.value : sum, 0n);
    visible.push({key:'other', label:'其他', value, color:'var(--app-cost-other)'});
  }
  return visible;
}

function sectorClip(start: number, end: number) {
  if (end - start >= 360) return 'circle(50%)';
  // Bound each hover target by the same radial lines that delimit its gradient colors.
  const steps = Math.max(1, Math.ceil((end - start) / 4));
  const edge = Array.from({length:steps + 1}, (_, index) => {
    const radians = (start + (end - start) * index / steps) * Math.PI / 180;
    return `${50 + 51 * Math.sin(radians)}% ${50 - 51 * Math.cos(radians)}%`;
  });
  return `polygon(50% 50%, ${edge.join(', ')})`;
}

function CostDonutPlot({slices, currency, title}: {slices: Slice[]; currency: string; title: string}) {
  const absolute = (value: bigint) => value < 0n ? -value : value;
  const total = slices.reduce((sum, slice) => sum + absolute(slice.value), 0n);
  if (!total) return <div className="tencent-cost-donut-empty">
    <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无数据" />
  </div>;
  const hasRefund = slices.some(slice => slice.value < 0n);
  const angle = (amount: bigint) => Number(amount) / Number(total) * 360;
  let cumulative = 0n;
  const segments = slices.map(slice => {
    const start = angle(cumulative);
    cumulative += absolute(slice.value);
    return {...slice, start, end:angle(cumulative), share:costShare(absolute(slice.value), total), amount:costAmount(slice.value, currency)};
  });
  const stops = segments.map(({color, start, end}) => `${color} ${start}deg ${end}deg`);
  return <>
    <div className="tencent-cost-donut-content">
      <div className="tencent-cost-donut-ring" role="group" aria-label={title} style={{background:`conic-gradient(${stops.join(', ')})`}}>
        {segments.map(({key, label, start, end, share, amount}) => <Tooltip key={key} trigger={['hover', 'focus']} title={<>
          <div>{label}</div>
          <div>占比 {share}</div>
          <div>金额 {amount}</div>
        </>}>
          <button type="button" className="tencent-cost-donut-sector" aria-label={`${label} ${share} ${amount}`}
            style={{clipPath:sectorClip(start, end)}} />
        </Tooltip>)}
        <div className="tencent-cost-donut-center" aria-hidden="true">
          <span>{hasRefund ? '绝对值合计' : '合计'}</span>
          <strong title={costAmount(total, currency)}>{costAmount(total, currency)}</strong>
        </div>
      </div>
      <ul className="tencent-cost-donut-legend" aria-label={`${title}明细`} tabIndex={0}>
        {segments.map(slice => <li key={slice.key}>
          <span className="tencent-cost-donut-indicator">
            <i className="tencent-cost-color" aria-hidden="true" style={{background:slice.color}} />
            <span title={slice.label}>{slice.label}</span>
            <strong>{slice.share}</strong>
          </span>
          <span>{slice.amount}</span>
        </li>)}
      </ul>
    </div>
    {hasRefund && <p className="tencent-cost-donut-note">含净退款，按金额绝对值计算占比</p>}
  </>;
}

export function TencentCostDonut({dimension, base, start, end, current, currency, yearOptions, overview}: {
  dimension: 'month' | 'product';
  base: string;
  start: string;
  end: string;
  current: Dayjs;
  currency: string;
  yearOptions: {value: number; label: string}[];
  overview: ReturnType<typeof useResource<CostDashboard>>;
}) {
  const title = dimension === 'month' ? '月份总额占比' : '产品总额占比';
  const periodOptions: {value: Period; label: string}[] = [
    {value:'linked',label:'跟随费用概览'}, {value:'year',label:'年度'},
  ];
  if (dimension === 'product') periodOptions.push({value:'month',label:'月份'});
  const [period, setPeriod] = useState<Period>('linked');
  const [year, setYear] = useState<number>();
  const [month, setMonth] = useState<Dayjs>();
  const endMonth = dayjs(end).startOf('month');
  const selectedYear = year ?? endMonth.year();
  const selectedMonth = month ?? endMonth;
  const yearStart = current.year(selectedYear).startOf('year');
  const yearEnd = selectedYear === current.year() ? current : yearStart.endOf('year');
  const independentStart = period === 'year' ? yearStart : selectedMonth;
  const independentEnd = period === 'year' ? yearEnd : selectedMonth;
  const from = independentStart.format('YYYY-MM');
  const to = independentEnd.format('YYYY-MM');
  const sharesOverview = period === 'linked' || (from === start && to === end);
  const independent = useResource<CostDashboard>(sharesOverview ? null :
    `${base}/cost-dashboard${query({start_month:from, end_month:to, currency})}`);
  const result = sharesOverview ? overview : independent;
  const changePeriod = (next: Period) => {
    if (next === 'year' && year === undefined) setYear(endMonth.year());
    if (next === 'month' && month === undefined) setMonth(endMonth);
    setPeriod(next);
  };

  return <section aria-label={title}>
    <Card title={title}>
      <div className="tencent-cost-donut-controls">
        <Segmented aria-label={`${title}时间范围`} value={period} onChange={changePeriod}
          options={periodOptions} />
        {period === 'linked' && <span>{start === end ? start : `${start} 至 ${end}`}</span>}
        {period === 'year' && <Select aria-label={`${title}年度`} value={selectedYear} onChange={setYear} options={yearOptions} />}
        {period === 'month' && <DatePicker aria-label={`${title}月份`} picker="month" allowClear={false}
          minDate={dayjs('1970-01-01')} maxDate={current} value={selectedMonth}
          onChange={value => { if (value) setMonth(value.startOf('month')); }} />}
      </div>
      <ResourceState {...result} error={sharesOverview ? null : result.error}>{result.data &&
        <CostDonutPlot slices={costSlices(result.data, dimension)} currency={result.data.currency} title={title} />}
      </ResourceState>
    </Card>
  </section>;
}

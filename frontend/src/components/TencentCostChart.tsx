import { useState } from 'react';
import { Button, Checkbox, Tooltip } from 'antd';
import { decimalValue } from './tencentPresentation';
import { costAmount, costChartColor, costShare, costTailKeys, costTrend, type CostMonth, type CostProduct } from './tencentCostDashboard';

const unidentifiedKey = 'unidentified';

function amountStatus(month?: CostMonth) {
  if (!month) return '未到期';
  if (month.status === 'pending') return '等待采集';
  if (month.status === 'not_due' && !month.missing_dates?.length) return '未到采集日';
  if (month.total === null) return '有缺口';
  if (month.status === 'failed_retained' || month.status === 'refreshing_retained') return '待复核';
  if (month.missing_dates?.length) return '有缺口';
  if (month.source_granularity === 'day') return '待核对';
  return month.coverage_complete ? undefined : '有缺口';
}

export function TencentCostChart({months, data, products, mode, currency}: {
  months: string[];
  data: CostMonth[];
  products: CostProduct[];
  mode: 'total' | 'product';
  currency: string;
}) {
  const [selected, setSelected] = useState<Set<string> | null>(null);
  const mapped = products.filter(row => row.mapping_status === 'mapped' && row.business_code);
  const unidentified = products.filter(row => row.mapping_status !== 'mapped' || !row.business_code);
  const options = mapped.map((product, index) => ({
    key: product.key,
    name: product.source_name,
    color: costChartColor(index),
    value: (month:string) => decimalValue(product.amounts[month]),
    compare: (month:string) => product.comparisons?.[month],
  }));
  if (unidentified.length) {
    options.push({
      key:unidentifiedKey, name:'未识别产品', color:'var(--app-muted)',
      value: month => {
        const amounts = unidentified.map(row => decimalValue(row.amounts[month])).filter(amount => amount !== null);
        return amounts.length ? amounts.reduce((sum, amount) => sum + amount, 0n) : null;
      },
      compare: () => undefined,
    });
  }
  const visible = options.filter(option => selected === null || selected.has(option.key));
  const noProductsSelected = mode === 'product' && options.length > 0 && visible.length === 0;
  const lookup = new Map(data.map(month => [month.month, month]));
  const stacks = months.map(month => {
    const bill = lookup.get(month);
    const monthlyProducts = mode === 'product' ? visible.flatMap(option => {
      const amount = option.value(month);
      return amount === null ? [] : [{key:option.key, name:option.name, color:option.color, amount, change:option.compare(month)}];
    }) : [];
    const tail = costTailKeys(monthlyProducts.map(part => ({...part, keepSeparate:part.key === unidentifiedKey})));
    const segments = monthlyProducts.filter(part => !tail.has(part.key));
    if (tail.size) {
      const other = monthlyProducts.reduce((sum, part) => tail.has(part.key) ? sum + part.amount : sum, 0n);
      segments.push({key:'other', name:'其他', color:'var(--app-cost-other)', amount:other, change:undefined});
    }
    const total = mode === 'total' ? decimalValue(bill?.total) :
      segments.length ? segments.reduce((sum, part) => sum + part.amount, 0n) :
      bill?.coverage_complete && !noProductsSelected ? 0n : null;
    const plotted = mode === 'total' && total !== null ? [{
      key:'total', name:'总额', color:'var(--app-auxiliary)', amount:total,
      change:bill ? {mom:bill.mom, yoy:bill.yoy} : undefined,
    }] : segments;
    const positive = plotted.reduce((sum, part) => part.amount > 0n ? sum + part.amount : sum, 0n);
    const negative = plotted.reduce((sum, part) => part.amount < 0n ? sum - part.amount : sum, 0n);
    const selectedVolume = monthlyProducts.reduce((sum, part) => sum + (part.amount < 0n ? -part.amount : part.amount), 0n);
    return {month, bill, total, plotted, positive, negative, selectedVolume};
  });
  const positiveMax = stacks.reduce((max, stack) => stack.positive > max ? stack.positive : max, 0n);
  const negativeMax = stacks.reduce((max, stack) => stack.negative > max ? stack.negative : max, 0n);
  const range = positiveMax + negativeMax || 1n;
  const height = (value: bigint) => Number(value * 10000n / range) / 100;
  const zero = height(positiveMax || (!negativeMax ? range : 0n));
  const columnWidth = Math.max(88, ...stacks.map(stack => costAmount(stack.total, currency).length * 8 + 16));

  return <>
    {mode === 'product' && options.length > 0 && <section className="tencent-cost-product-filter" aria-label="展示产品">
      <div className="tencent-cost-product-filter-actions">
        <Button size="small" onClick={() => setSelected(null)}>全选</Button>
        <Button size="small" onClick={() => setSelected(new Set())}>取消全选</Button>
      </div>
      <div className="tencent-cost-product-options">
        {options.map(option => <Checkbox key={option.key} checked={selected === null || selected.has(option.key)}
          onChange={({target}) => {
            const next = new Set(selected ?? options.map(item => item.key));
            if (target.checked) next.add(option.key);
            else next.delete(option.key);
            setSelected(next);
          }}>
          <i className="tencent-cost-color" aria-hidden="true" style={{background:option.color}} />{option.name}
        </Checkbox>)}
      </div>
    </section>}
    {noProductsSelected && <p className="tencent-cost-chart-empty">未选择产品</p>}
    <div className="tencent-cost-chart-scroll" role="region" aria-label="月度费用柱形图" tabIndex={0}>
      <div className="tencent-cost-chart" style={{gridTemplateColumns:`repeat(${months.length}, minmax(${columnWidth}px, 1fr))`}}>
        {stacks.map(stack => {
          let positive = 0n;
          let negative = 0n;
          const status = amountStatus(stack.bill);
          const labelTop = stack.positive ? zero - height(stack.positive) : zero;
          return <div key={stack.month} className="tencent-cost-chart-month">
            <div className="tencent-cost-chart-plot">
              <div className="tencent-cost-chart-baseline" style={{top:`${zero}%`}} />
              {stack.plotted.map(part => {
                if (part.amount === 0n) return null;
                const magnitude = part.amount < 0n ? -part.amount : part.amount;
                const size = height(magnitude);
                let top = zero + height(negative);
                if (part.amount > 0n) {
                  positive += part.amount;
                  top = zero - height(positive);
                } else {
                  negative -= part.amount;
                }
                const amount = costAmount(part.amount, currency);
                const label = `${stack.month} ${part.name} ${amount}`;
                return <Tooltip key={part.key} trigger={['hover', 'focus']} title={<>
                  <div>{mode === 'product' ? part.name : `${stack.month} · ${part.name}`}</div>
                  <div>金额 {amount}</div>
                  {mode === 'product' && <div>占比 {costShare(magnitude, stack.selectedVolume)}</div>}
                  {part.key !== 'other' && <>
                    <div>同比 {costTrend(part.change?.yoy)}</div>
                    <div>环比 {costTrend(part.change?.mom)}</div>
                  </>}
                </>}>
                  <button type="button" className="tencent-cost-chart-segment" aria-label={label}
                    style={{top:`${top}%`, height:`${size}%`, background:part.color}} />
                </Tooltip>;
              })}
              {!noProductsSelected && <span className="tencent-cost-chart-amount" style={{top:`${labelTop}%`}}>
                {stack.total === 0n ? '0' : costAmount(stack.total, currency)}
              </span>}
            </div>
            <div className="tencent-cost-chart-label">{stack.month}{status && <small>{status}</small>}</div>
          </div>;
        })}
      </div>
    </div>
  </>;
}

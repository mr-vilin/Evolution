import { Card, Tag } from 'antd';
import { costAmount, costChangeReasons, costPercent, costTrend, type Change, type CostMetrics } from './tencentCostDashboard';

export function TencentCostChangeTag({label, value}: {label?: string; value?: Change}) {
  const reason = value?.reason ? costChangeReasons[value.reason] : undefined;
  const percent = value?.value == null ? null : Number(value.value);
  const color = percent === null || percent === 0 ? undefined : percent > 0 ? 'error' : 'success';
  return <span className="tencent-cost-metric-change" title={reason}>
    {label && `${label} `}{percent === null && label ? '-' :
      <Tag color={color} variant="filled">{costTrend(value)}</Tag>}
  </span>;
}

export function TencentCostMetrics({metrics, currency}: {metrics?: CostMetrics; currency:string}) {
  const year = metrics?.year;
  const last = metrics?.last_month;
  const current = metrics?.current_month;
  const products = metrics?.product_count;
  const topProducts = products?.top_products ?? [];
  const missing = current && current.missing_days > 0 ? `缺${current.missing_days}天` : '';
  return <section className="tencent-cost-metrics" aria-label="费用指标">
    <Card>
      <h2>本年度费用</h2>
      <div className="tencent-cost-metric-value">{costAmount(year?.total, currency)}</div>
      <div className="tencent-cost-metric-comparisons"><TencentCostChangeTag label="已结束月份同比" value={year?.yoy} /></div>
      <div className="tencent-cost-metric-footer">月平均费用 <strong>{costAmount(year?.monthly_average, currency)}</strong></div>
    </Card>
    <Card>
      <h2>上月费用</h2>
      <div className="tencent-cost-metric-value">{costAmount(last?.total, currency)}</div>
      <div className="tencent-cost-metric-comparisons">
        {last?.total === null && <span>待完整采集</span>}
        <TencentCostChangeTag label="环比" value={last?.mom} />
        <TencentCostChangeTag label="同比" value={last?.yoy} />
      </div>
      <div className="tencent-cost-metric-footer">
        <span>日平均费用 <strong>{costAmount(last?.daily_average, currency)}</strong></span>
        <TencentCostChangeTag label="日均环比" value={last?.daily_average_mom} />
      </div>
    </Card>
    <Card>
      <h2>本月费用</h2>
      <div className="tencent-cost-metric-value">{costAmount(current?.total, currency)}</div>
      <div className="tencent-cost-metric-comparisons">
        {current?.covered_through
          ? <span>截至 {current.covered_through}{missing && `（${missing}）`}</span>
          : missing && <span>{missing}</span>}
      </div>
      <div className="tencent-cost-metric-footer">
        <span>日平均费用 <strong>{costAmount(current?.daily_average, currency)}</strong></span>
        <TencentCostChangeTag label="日均环比" value={current?.daily_average_mom} />
      </div>
    </Card>
    <Card>
      <h2>{products?.has_unidentified ? '已识别费用产品数' : '上月费用产品数'}</h2>
      <div className="tencent-cost-metric-value">{products?.count ?? '-'}{products?.count != null && <small> 个</small>}</div>
      <div className="tencent-cost-metric-comparisons">
        <TencentCostChangeTag label="环比" value={products?.mom} />
        <TencentCostChangeTag label="同比" value={products?.yoy} />
        {products?.has_unidentified && <span>上月另有未识别费用</span>}
      </div>
      <div className="tencent-cost-metric-footer tencent-cost-product-leaders">
        {topProducts.length > 0 && <ul aria-label="上月费用前三产品">
          {topProducts.map((product, index) => <li key={index}>
            {product.name} <strong>{product.share === null ? '-' : costPercent(Number(product.share))}</strong>
          </li>)}
        </ul>}
      </div>
    </Card>
  </section>;
}

import { Card } from 'antd';
import { costAmount, costChange, costChangeReasons, type Change, type CostMetrics } from './tencentCostDashboard';

function MetricChange({label, value}: {label: string; value?: Change}) {
  const reason = value?.reason ? costChangeReasons[value.reason] : undefined;
  return <span className="tencent-cost-metric-change" title={reason}>
    {label} <strong>{costChange(value)}</strong>
  </span>;
}

export function TencentCostMetrics({metrics, currency}: {metrics?: CostMetrics; currency:string}) {
  const year = metrics?.year;
  const last = metrics?.last_month;
  const current = metrics?.current_month;
  const products = metrics?.product_count;
  return <section className="tencent-cost-metrics" aria-label="费用指标">
    <Card>
      <h2>本年度费用</h2>
      <div className="tencent-cost-metric-value">{costAmount(year?.total, currency)}</div>
      <div className="tencent-cost-metric-comparisons"><MetricChange label="已结束月份同比" value={year?.yoy} /></div>
      <div className="tencent-cost-metric-footer">月平均费用 <strong>{costAmount(year?.monthly_average, currency)}</strong></div>
    </Card>
    <Card>
      <h2>上月费用</h2>
      <div className="tencent-cost-metric-value">{costAmount(last?.total, currency)}</div>
      <div className="tencent-cost-metric-comparisons">
        {last?.total === null && <span>待完整采集</span>}
        <MetricChange label="环比" value={last?.mom} />
        <MetricChange label="同比" value={last?.yoy} />
      </div>
      <div className="tencent-cost-metric-footer">
        <span>日平均费用 <strong>{costAmount(last?.daily_average, currency)}</strong></span>
        <MetricChange label="日均环比" value={last?.daily_average_mom} />
      </div>
    </Card>
    <Card>
      <h2>本月费用</h2>
      <div className="tencent-cost-metric-value">{costAmount(current?.total, currency)}</div>
      <div className="tencent-cost-metric-comparisons">
        {current && <span>
          已采集 {current.covered_days} 天，缺 {current.missing_days} 天
          {current.covered_through && ` · 截至 ${current.covered_through}`}
        </span>}
      </div>
      <div className="tencent-cost-metric-footer">
        <span>日平均费用 <strong>{costAmount(current?.daily_average, currency)}</strong></span>
        <MetricChange label="日均环比" value={current?.daily_average_mom} />
      </div>
    </Card>
    <Card>
      <h2>{products?.has_unidentified ? '已识别费用产品数' : '上月费用产品数'}</h2>
      <div className="tencent-cost-metric-value">{products?.count ?? '-'}{products?.count != null && <small> 个</small>}</div>
      <div className="tencent-cost-metric-comparisons">
        <MetricChange label="环比" value={products?.mom} />
        <MetricChange label="同比" value={products?.yoy} />
      </div>
      <div className="tencent-cost-metric-footer">{products?.has_unidentified && '上月另有未识别费用'}</div>
    </Card>
  </section>;
}

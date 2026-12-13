import dayjs from 'dayjs';
import { decimalValue } from './tencentPresentation';

export interface Change { value: string | null; reason: string | null }
export interface CostMonth {
  month: string;
  total: string | null;
  status: string;
  coverage_complete: boolean;
  reconciliation_status?: 'unreconciled' | 'collected' | 'reconciled';
  reconciling?: boolean;
  source_granularity?: string | null;
  covered_through?: string | null;
  missing_dates?: string[];
  due_date: string;
  latest_success_at: string | null;
  mom: Change;
  yoy: Change;
}
export interface CostProduct {
  key: string;
  source_name: string;
  business_code: string | null;
  mapping_status: string;
  amounts: Record<string, string | null>;
  total: string;
  comparisons?: Record<string, {mom: Change; yoy: Change}>;
}
export interface CostMetrics {
  year: { total: string | null; monthly_average: string | null; yoy: Change };
  last_month: { total: string | null; daily_average: string | null; mom: Change; yoy: Change; daily_average_mom: Change };
  current_month: {
    total: string | null;
    daily_average: string | null;
    covered_through: string | null;
    covered_days: number;
    missing_days: number;
    daily_average_mom: Change;
  };
  product_count: {
    count: number | null;
    has_unidentified: boolean;
    mom: Change;
    yoy: Change;
    top_products?: {name: string; share: string | null}[];
  };
}
export interface CostDashboard {
  currency: string;
  months: CostMonth[];
  products: CostProduct[];
  metrics?: CostMetrics;
}

export interface CostCoverage extends CostDashboard {
  available_months: string[];
}
export const costStatuses: Record<string,string> = {
  complete:'完整月已覆盖', missing:'未同步 / 缺口', not_due:'未到同步日', incomplete:'累计未完整',
  failed_retained:'采集失败，保留上次完整费用', refreshing_retained:'更新中，保留上次完整费用',
  failed:'采集失败 / 缺口', pending:'等待采集',
};
export const costChangeReasons: Record<string,string> = {
  incomplete_coverage:'覆盖不完整', zero_denominator:'对照期为零', incomparable_basis:'口径不可比',
  latest_collection_failed:'最近采集失败', latest_collection_pending:'最近采集未完成',
};

export function currentCostMonth() {
  const date = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
  return dayjs(date).startOf('month');
}

export function costAmount(value: bigint | string | null | undefined, currency: string) {
  const amount = typeof value === 'bigint' ? value : decimalValue(value);
  if (amount === null) return '-';
  const cents = (amount < 0n ? -amount : amount) / 1_000_000n;
  const whole = (cents / 100n).toLocaleString('en-US');
  const fraction = String(cents % 100n).padStart(2, '0');
  const symbol = {CNY:'¥', USD:'US$', HKD:'HK$'}[currency] ?? `${currency} `;
  return `${amount < 0n && cents ? '−' : ''}${symbol}${whole}.${fraction}`;
}

export function costChange(value?: Change) {
  if (value?.value == null) return '-';
  const percent = Number(value.value);
  return `${percent > 0 ? '+' : ''}${percent.toLocaleString('en-US', {maximumFractionDigits:2})}%`;
}

export function costPercent(value: number) {
  return `${value.toLocaleString('en-US', {maximumFractionDigits:2})}%`;
}

export function costShare(amount: bigint, total: bigint) {
  return costPercent(total ? Number(amount) / Number(total) * 100 : 0);
}

export function costTrend(value?: Change) {
  if (value?.value == null) return '-';
  const percent = Number(value.value);
  const arrow = percent > 0 ? '↑ ' : percent < 0 ? '↓ ' : '';
  return arrow + costPercent(Math.abs(percent));
}

export function costTailKeys(items: {key: string; amount: bigint; keepSeparate?: boolean}[]) {
  const amounts = items.map(item => ({...item, weight: item.amount < 0n ? -item.amount : item.amount}));
  const total = amounts.reduce((sum, item) => sum + item.weight, 0n);
  const ranked = amounts.filter(item => item.weight > 0n && !item.keepSeparate)
    .sort((left, right) => left.weight === right.weight
      ? left.key.localeCompare(right.key)
      : left.weight < right.weight ? -1 : 1);
  const tail = new Set<string>();
  let cumulative = 0n;
  for (const {key, weight} of ranked) {
    if ((cumulative + weight) * 10n > total) break;
    tail.add(key);
    cumulative += weight;
  }
  return tail;
}

export function costChartColor(index: number) {
  return ['var(--app-primary)', 'var(--app-auxiliary)', 'var(--app-accent)', '#16846e'][index] ??
    `hsl(${(47 + index * 137.508) % 360} 55% ${index % 2 ? 42 : 57}%)`;
}

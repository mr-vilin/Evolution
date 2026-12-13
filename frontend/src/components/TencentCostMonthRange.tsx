import { DatePicker } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';

export type CostMonthRange = [Dayjs, Dayjs];

export function TencentCostMonthRange({value, onChange, max, availableMonths}: {
  value: CostMonthRange | null;
  onChange: (range: CostMonthRange) => void;
  max: Dayjs;
  availableMonths?: string[];
}) {
  const available = availableMonths?.map(month => dayjs(`${month}-01`));
  const disabled = available?.length === 0;
  return <DatePicker.RangePicker picker="month" value={value} allowClear={false}
    placeholder={['开始月份', '结束月份']} minDate={available?.[0] ?? dayjs('1970-01-01')}
    maxDate={available?.[available.length - 1] ?? max} disabled={disabled} allowEmpty={[disabled, disabled]}
    disabledDate={(date, {from, type}) => {
      if (!available) return Boolean(from && Math.abs(date.diff(from, 'month')) >= 120);
      return !available.some(month => {
        if (from && Math.abs(month.diff(from.startOf('month'), 'month')) >= 120) return false;
        if (type === 'decade') return Math.floor(month.year() / 10) === Math.floor(date.year() / 10);
        return month.isSame(date, type === 'year' ? 'year' : 'month');
      });
    }}
    onChange={dates => {
      if (!dates?.[0] || !dates[1]) return;
      const start = dates[0].startOf('month');
      const end = dates[1].startOf('month');
      if (availableMonths && ![start, end].every(month => availableMonths.includes(month.format('YYYY-MM')))) return;
      if (end.diff(start, 'month') < 120) onChange([start, end]);
    }} />;
}

import { DatePicker } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';

export type CostMonthRange = [Dayjs, Dayjs];

export function TencentCostMonthRange({value, onChange, max}: {
  value: CostMonthRange;
  onChange: (range: CostMonthRange) => void;
  max: Dayjs;
}) {
  return <DatePicker.RangePicker picker="month" value={value} allowClear={false}
    placeholder={['开始月份', '结束月份']} minDate={dayjs('1970-01-01')} maxDate={max}
    disabledDate={(date, {from}) => Boolean(from && Math.abs(date.diff(from, 'month')) >= 120)}
    onChange={dates => {
      if (!dates?.[0] || !dates[1]) return;
      const start = dates[0].startOf('month');
      const end = dates[1].startOf('month');
      if (end.diff(start, 'month') < 120) onChange([start, end]);
    }} />;
}

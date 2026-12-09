import { useRef, useState } from 'react';
import { Alert, Button, Modal, Space, Tag } from 'antd';
import dayjs from 'dayjs';
import { request } from '../services/http';
import { useResource } from '../services/useResource';
import { ResourceState } from './ResourceState';
import { costAmount } from './tencentCostDashboard';
import type { CostJob } from './TencentCostJobDetail';

type DayExpense = {
  date:string; total:string | null; trend:'up' | 'down' | null;
  source:'collected' | 'restored' | null; future:boolean;
};
type CalendarData = {
  days:DayExpense[]; currency:string; missing_dates:string[];
  fillable_dates:string[]; differs_from_reconciled:boolean;
};
const weekdays = ['一', '二', '三', '四', '五', '六', '日'];

export function TencentCostCalendar({base, month, canEdit, onClose, onJob}: {
  base:string; month:string; canEdit:boolean; onClose:()=>void; onJob:(id:string)=>void;
}) {
  const result = useResource<CalendarData>(base + '/cost-calendar/' + month);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const key = useRef<string | null>(null);
  const firstWeekday = (dayjs(month + '-01').day() + 6) % 7;
  const calendar = result.data;
  async function fillDates() {
    if (busy) return;
    key.current ??= crypto.randomUUID();
    setBusy(true);
    setError('');
    try {
      const job = await request<CostJob>(base + '/collection-daily-fills', {
        method:'POST', body:{month, idempotency_key:key.current},
      });
      onJob(job.data.id);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '补采任务提交失败');
      result.reload();
    } finally {
      setBusy(false);
    }
  }
  return <Modal centered open title={month + ' 日费用'} width={840} onCancel={onClose} footer={<Space wrap>
    <Button onClick={onClose}>关闭</Button>
    <Button onClick={result.reload}>刷新</Button>
    {canEdit && Boolean(calendar?.fillable_dates.length) &&
      <Button type="primary" loading={busy} onClick={() => void fillDates()}>补采日费用</Button>}
  </Space>}>
    <ResourceState {...result}>
      {calendar && <Space orientation="vertical" size={12} style={{width:'100%'}}>
        {calendar.differs_from_reconciled && <Alert showIcon type="warning" title="日费用合计与已核对的整月金额不一致" />}
        {calendar.missing_dates.length > 0 && <div className="secondary-text">
          缺{calendar.missing_dates.length}天
          {calendar.fillable_dates.length === 0 && '，当前没有可补采的日期'}
        </div>}
        {error && <Alert showIcon type="error" title={error} />}
        <div className="tencent-cost-calendar-scroll">
          <div className="tencent-cost-calendar" aria-label={month + ' 日费用日历'}>
            {weekdays.map(day => <div key={day} className="tencent-cost-calendar-weekday">周{day}</div>)}
            {Array.from({length:firstWeekday}, (_, index) => <div aria-hidden="true" key={index} />)}
            {calendar.days.map(day => <div key={day.date} className="tencent-cost-calendar-day" aria-label={day.date}>
              <time dateTime={day.date}>{Number(day.date.slice(-2))}日</time>
              <span>{day.future && day.total === null ? '未统计' : costAmount(day.total, calendar.currency)}</span>
              {!day.future && <Tag color={day.trend === 'up' ? 'success' : day.trend === 'down' ? 'error' : 'default'}
                title={day.trend === 'up' ? '较前一日上升' : day.trend === 'down' ? '较前一日下降' : '持平或无法比较'}>
                {day.trend === 'up' ? '↑' : day.trend === 'down' ? '↓' : '-'}
              </Tag>}
              {day.source === 'restored' && <span className="tencent-cost-calendar-source">原日采集金额</span>}
            </div>)}
          </div>
        </div>
      </Space>}
    </ResourceState>
  </Modal>;
}

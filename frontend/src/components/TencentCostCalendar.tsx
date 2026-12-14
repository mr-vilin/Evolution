import { useRef, useState } from 'react';
import { Alert, Button, Modal, Space, theme } from 'antd';
import dayjs from 'dayjs';
import { request } from '../services/http';
import { useResource } from '../services/useResource';
import { ResourceState } from './ResourceState';
import { costAmount } from './tencentCostDashboard';

type AverageLevel = 'within_average' | 'within_20_percent' | 'over_20_percent';
type DayExpense = {
  date:string; total:string | null; average_level:AverageLevel | null;
  source:'collected' | 'restored' | null; future:boolean; pending_confirmation?:boolean;
};
type CalendarData = {
  days:DayExpense[]; currency:string; missing_dates:string[];
  fill_gap_dates:string[]; fillable_dates:string[]; publish_billing:boolean; differs_from_reconciled:boolean;
  daily_average:string | null; reconciliation_difference:string | null;
};
const weekdays = ['一', '二', '三', '四', '五', '六', '日'];
const averageLabels = {within_average:'不高于日均费用', within_20_percent:'高出日均费用不超过 20%',
  over_20_percent:'高出日均费用超过 20%', unavailable:'无法计算'};

export function TencentCostCalendar({base, month, canEdit, onClose, onFill}: {
  base:string; month:string; canEdit:boolean; onClose:()=>void; onFill:()=>void;
}) {
  const { token } = theme.useToken();
  const result = useResource<CalendarData>(base + '/cost-calendar/' + month);
  const [confirmFill, setConfirmFill] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const key = useRef<string | null>(null);
  const firstWeekday = (dayjs(month + '-01').day() + 6) % 7;
  const calendar = result.data;
  const missingDates = calendar?.publish_billing ? calendar.fill_gap_dates : calendar?.missing_dates;
  const averageBackgrounds = {within_average:token.colorSuccessBg, within_20_percent:token.colorWarningBg,
    over_20_percent:token.colorErrorBg, unavailable:token.colorFillSecondary};
  const trailingDays = (7 - (firstWeekday + (calendar?.days.length ?? 0)) % 7) % 7;
  async function fillDates() {
    if (busy || !canEdit || !calendar?.fillable_dates.length) return;
    key.current ??= crypto.randomUUID();
    setBusy(true);
    setError('');
    try {
      await request(base + '/collection-daily-fills', {
        method:'POST', body:{month, idempotency_key:key.current, confirmed_dates:calendar.fillable_dates,
          expected_publish_billing:calendar.publish_billing},
      });
      onFill();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '补采任务提交失败');
    } finally {
      setBusy(false);
    }
  }
  return <><Modal centered open title={month + ' 单日费用'} width={840} onCancel={onClose} footer={
    <div className="tencent-cost-calendar-footer">
      <span>日均费用：{costAmount(calendar?.daily_average, calendar?.currency ?? 'CNY')}</span>
      <Space wrap>
        <Button onClick={onClose}>关闭</Button>
        <Button onClick={result.reload}>刷新</Button>
        {canEdit && Boolean(calendar?.fillable_dates.length) &&
          <Button type="primary" onClick={() => {setError(''); setConfirmFill(true);}}>补采单日费用</Button>}
      </Space>
    </div>}>
    <ResourceState {...result}>
      {calendar && <Space orientation="vertical" size={12} style={{width:'100%'}}>
        {calendar.differs_from_reconciled && <Alert showIcon type="warning"
          title={<>单日费用合计与已核对的整月金额不一致{calendar.reconciliation_difference != null &&
            `，差额 ${costAmount(calendar.reconciliation_difference, calendar.currency).replace('¥', '')} 元`}</>} />}
        {Boolean(missingDates?.length) && <div className="secondary-text">
          {calendar.publish_billing && '看板'}缺{missingDates?.length}天
          {calendar.fillable_dates.length === 0 && '，当前没有可补采的日期'}
        </div>}
        <div className="tencent-cost-calendar-scroll">
          <div className="tencent-cost-calendar" aria-label={month + ' 单日费用日历'}>
            {weekdays.map(day => <div key={day} className="tencent-cost-calendar-weekday">周{day}</div>)}
            {Array.from({length:firstWeekday}, (_, index) => <div aria-hidden="true" key={`leading-${index}`} />)}
            {calendar.days.map(day => {
              const level = day.average_level ?? 'unavailable';
              const pending = day.pending_confirmation;
              return <div key={day.date} className="tencent-cost-calendar-day" aria-label={day.date}
                title={pending ? '单日费用待确认' : averageLabels[level]}
                style={{backgroundColor:pending ? token.colorWarningBg : averageBackgrounds[level]}}>
                <time dateTime={day.date}>{Number(day.date.slice(-2))}日</time>
                <span>{pending ? '0元' : day.future && day.total === null ? '未统计' : costAmount(day.total, calendar.currency)}</span>
                {pending && <span className="tencent-cost-calendar-source">单日费用待确认</span>}
                {day.source === 'restored' && <span className="tencent-cost-calendar-source">原单日采集金额</span>}
              </div>;
            })}
            {Array.from({length:trailingDays}, (_, index) => <div aria-hidden="true" key={`trailing-${index}`} />)}
          </div>
        </div>
      </Space>}
    </ResourceState>
  </Modal>
  <Modal centered open={confirmFill} title="确认补采单日费用"
    okText="开始补采" cancelText="取消" confirmLoading={busy} okButtonProps={{disabled:!canEdit}}
    closable={!busy} mask={{closable:!busy}} keyboard={!busy} cancelButtonProps={{disabled:busy}}
    onCancel={() => {if (!busy) setConfirmFill(false);}} onOk={() => void fillDates()}>
    <p>{calendar?.publish_billing ? '补采成功后，这些日期的费用将计入看板。' : `是否补采 ${month} 缺失的单日费用？`}</p>
    <p>{calendar?.fillable_dates.join('、')}</p>
    {error && <Alert showIcon type="error" title={error} />}
  </Modal></>;
}

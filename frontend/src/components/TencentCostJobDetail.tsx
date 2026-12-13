import { useRef, useState } from 'react';
import { Alert, App, Button, Descriptions, Form, Select, Space, Table, Tag } from 'antd';
import { ArrowLeftOutlined, ArrowRightOutlined } from '@ant-design/icons';
import { decimalValue, formatTencentTime, TencentTime } from './tencentPresentation';
import { request } from '../services/http';

type Reconciliation = {missing_days:number;total:string;difference:string | null;adjustment_amount?:string;previous_total?:string | null};
export interface CostAttempt {
  id: string; attempt_no: number; status: string; error_code?: string | null; return_state?: string;
  input_capture_status?: string; output_capture_status?: string;
  reconciliation?: Reconciliation | null;
  request_id?: string | null; failure_evidence?: Record<string, unknown> | null;
  started_at?: string | null; finished_at?: string | null;
  execution_input: Record<string, unknown>; execution_output: Record<string, unknown> | null;
}
export interface CostScopePeriod {granularity:string;period_key:string;month?:string;begin?:string;end_exclusive?:string;expansion_reason?:string|null}
export interface CostJob {
  task_type?:string; display_status?:string; started_at?:string | null; finished_at?:string | null;
  reconciliation?:Reconciliation | null;
  missing_daily_dates?:string[];
  create_time?:string | null; first_started_at?:string | null; latest_started_at?:string | null; attempt_count?:number; executor_name?:string | null;
  batch_started_at?:string | null;
  latest_attempt?:Omit<CostAttempt, 'execution_input'> | null;
  requested_scope?: {scope:string;start_date?:string;end_date?:string}; requested_periods?: CostScopePeriod[]; scope_status?:string; earlier_history_unknown?:boolean; expanded?:boolean; expansion_reasons?:string[]; not_due?:Array<string|CostScopePeriod>; outside_known_source_window?:Array<string|CostScopePeriod>;
  id: string; month: string | null; granularity?: 'day' | 'month'; period_key?: string; periods?: CostScopePeriod[]; deferred_periods?: Array<string|CostScopePeriod>; blocked_periods?: Array<{period_key:string;reason_code:string}>; kind?: 'batch' | 'period'; parent_job_id?: string | null; children?: CostJob[]; deferred_months?: string[]; blocked_months?: Array<{month:string;reason_code:string}>; months?: string[]; scheduled_at?: string | null; status: string; error_code?: string | null; source_job_id?: string | null;
  next_attempt_at?: string | null; deadline_at?: string | null; queue_deadline_at?: string | null; attempts?: CostAttempt[];
}
export const costExecutionStatuses = {
  waiting: '等待执行',
  running: '执行中',
  succeeded: '执行成功',
  failed: '执行失败',
  stopped: '已停止',
};
const costStatuses: Record<string, string> = {
  ...costExecutionStatuses,
  pending: costExecutionStatuses.waiting,
  waiting_daily: costExecutionStatuses.waiting,
  waiting_previous: costExecutionStatuses.waiting,
  retry_wait: costExecutionStatuses.waiting,
  unknown: '结果未知',
  partial_failed: '部分失败，仍有缺口',
  no_work: '无待同步期间',
};
export function costJobReason(code?:string | null, granularity?: CostJob['granularity']) {
  if (code==='TENCENT_TIMEOUT') return '腾讯云接口调用超时';
  if (code==='TENCENT_COST_EXECUTOR_LOST') return '执行器失联，结果未知';
  if (code==='TENCENT_RATE_LIMITED') return '腾讯云接口调用频率受限';
  if (code==='TENCENT_UNAVAILABLE') return '腾讯云服务暂不可用';
  if (code==='TENCENT_COLLECTION_DISABLED') return '自动采集已关闭';
  if (code==='TENCENT_COLLECTION_REPLACED') return '已切换到新的自动采集计划';
  if (code==='TENCENT_COST_NOT_READY') return '腾讯云账单尚未就绪';
  if (code==='TENCENT_COST_TOTAL_MISMATCH') return '账单金额不一致';
  if (code==='TENCENT_COST_DETAIL_MISMATCH') return '账单明细不一致';
  if (code==='TENCENT_COST_ZERO_UNCONFIRMED') return granularity === 'day' ? '单日费用待确认' : '腾讯云暂未提供可确认的费用';
  return code || '-';
}
export function costStatusTag(status: string) {
  return <Tag color={status === 'succeeded' ? 'success' : status === 'failed' ? 'error' : status === 'partial_failed' || status === 'unknown' ? 'warning' : status === 'running' ? 'processing' : 'default'}>{costStatuses[status] ?? '未知状态'}</Tag>;
}
export const costTaskTypes: Record<string,string> = {
  daily:'每日采集', monthly:'每月核对', manual:'手工采集', reconcile:'手工核对', daily_fill:'补采单日费用',
};
const scopePeriodName=(period:CostScopePeriod)=>period.period_key+'（'+(period.granularity==='month'?'完整月':'单日')+'）';
const scopeList=(periods:Array<string|CostScopePeriod>)=>periods.map(period=>typeof period==='string'?period:scopePeriodName(period)).join('、');
const time = formatTencentTime;

function displayAmount(value?: string | null) {
  const units = decimalValue(value);
  if (units === null) return '-';
  const cents = units / 1000000n;
  const absolute = cents < 0n ? -cents : cents;
  return `${cents < 0n ? '-' : ''}${absolute / 100n}.${String(absolute % 100n).padStart(2, '0')}元`;
}

function attemptResult(attempt: Pick<CostAttempt,'status'|'error_code'|'execution_output'|'reconciliation'>,
  granularity?: CostJob['granularity'], reconciliation?: Reconciliation | null) {
  if (attempt.status === 'running' || attempt.status === 'pending') return '-';
  if (attempt.status !== 'succeeded') return costJobReason(attempt.error_code, granularity);
  const output = attempt.execution_output;
  const check = reconciliation ?? attempt.reconciliation;
  if (check) {
    if (check.missing_days) return `缺账${check.missing_days}天，核对差额${displayAmount(check.adjustment_amount)}`;
    return `核对成功，差额${displayAmount(check.difference)}`;
  }
  if (typeof output?.row_count === 'number' && typeof output.total === 'string') {
    return `采集 ${output.row_count} 条，账单金额 ${displayAmount(output.total)}`;
  }
  return '写入费用完成';
}

export function collectionResult(job: CostJob) {
  if (job.kind === 'batch' && job.task_type === 'daily_fill') {
    return job.status === 'succeeded' ? '单日费用补采结束' : job.status === 'partial_failed' ? '部分日期仍有缺口' : '-';
  }
  const latest = job.latest_attempt ?? job.attempts?.at(-1);
  if (job.status === 'running' || (job.status === 'pending' && !latest)) return '-';
  if (job.status === 'retry_wait' || job.status === 'pending') return costJobReason(latest?.error_code ?? job.error_code, job.granularity);
  if (job.status === 'stopped' || job.status === 'failed') return costJobReason(job.error_code ?? latest?.error_code, job.granularity);
  if (latest) return attemptResult(latest, job.granularity, job.status === 'succeeded' ? job.reconciliation : undefined);
  return attemptResult({status:job.status,error_code:job.error_code,execution_output:null},job.granularity,job.reconciliation);
}

export function TencentCostJobDetail({ job, account, canRerun, onRerun }: { job: CostJob; account?: {alias:string;uin:string}; canRerun: boolean; onRerun: (jobId: string) => void }) {
  const { message } = App.useApp();
  const isDailyFill = job.kind === 'batch' && job.task_type === 'daily_fill';
  const remainingDates = isDailyFill && job.finished_at ? job.missing_daily_dates : undefined;
  const [view, setView] = useState<'initial' | 'detail' | 'history'>('initial');
  const [reason,setReason] = useState<'after_fix' | 'refresh_result'>('after_fix');
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState<string | null>(null);
  const keys = useRef(new Map<string,string>());
  async function rerun() {
    const intent = `${job.id}:${reason}`;
    const key = keys.current.get(intent) ?? crypto.randomUUID(); keys.current.set(intent,key);
    setBusy(true);setError(null);
    try {
      const result = await request<CostJob>(`/admin/api/tencent/cost-jobs/${job.id}/rerun`,{method:'POST',body:{idempotency_key:key,reason}});
      message.success(`重跑任务 #${result.data.id} 已受理`);onRerun(result.data.id);
    } catch (failure) { setError(failure instanceof Error ? failure.message : '受理结果未确认，请用同一原因重试核实'); }
    finally { setBusy(false); }
  }
  if (view === 'history') {
    return <div className="tencent-cost-job-viewport">
      <div key="history" className="tencent-cost-job-view-history">
        <Space orientation="vertical" size={16} style={{width:'100%'}}>
          {isDailyFill ? <Table<CostJob> size="small" rowKey="id" pagination={{pageSize:5, showSizeChanger:false, hideOnSinglePage:true}}
            dataSource={[...(job.children ?? [])].sort((a,b)=>(a.period_key ?? '').localeCompare(b.period_key ?? ''))}
            scroll={{x:900}} columns={[
              {key:'date',title:'采集日期',width:130,render:(_,child)=>child.period_key ?? '-'},
              {key:'number',title:'执行次数',width:110,render:(_,child)=>child.attempt_count ?? 0},
              {key:'status',title:'状态',width:120,render:(_,child)=>costStatusTag(child.display_status ?? child.status)},
              {key:'result',title:'执行结果',render:(_,child)=>collectionResult(child)},
              {key:'start',title:'执行时间',width:176,render:(_,child)=><TencentTime value={child.latest_started_at}/>},
              {key:'finish',title:'结束时间',width:176,render:(_,child)=><TencentTime value={child.finished_at ?? child.latest_attempt?.finished_at}/>},
            ]} /> : <Table<CostAttempt> size="small" rowKey="id" pagination={false}
            dataSource={[...(job.attempts ?? [])].sort((a,b)=>b.attempt_no-a.attempt_no)}
            scroll={{x:900}} columns={[
              {key:'number',title:'执行次数',width:110,render:(_,attempt)=>`第 ${attempt.attempt_no} 次`},
              {key:'status',title:'状态',width:120,render:(_,attempt)=>costStatusTag(attempt.status)},
              {key:'result',title:'执行结果',render:(_,attempt)=>attemptResult(attempt, job.granularity)},
              {key:'start',title:'执行时间',width:176,render:(_,attempt)=><TencentTime value={attempt.started_at}/>},
              {key:'finish',title:'结束时间',width:176,render:(_,attempt)=><TencentTime value={attempt.finished_at}/>},
            ]} />}
          <div className="tencent-cost-job-history-action">
            <Button autoFocus aria-label="返回详情" icon={<ArrowLeftOutlined aria-hidden />} onClick={() => setView('detail')}>返回详情</Button>
          </div>
        </Space>
      </div>
    </div>;
  }
  return <div className="tencent-cost-job-viewport">
    <div key="detail" className={view === 'detail' ? 'tencent-cost-job-view-detail' : undefined}>
      <Space orientation="vertical" size={16} style={{width:'100%'}}>
        <Descriptions column={{xs:1,md:2}} items={[
          {key:'account',label:'主账号',children:account ? `${account.alias}（${account.uin}）` : '-',span:'filled'},
          {key:'type',label:'任务类型',children:costTaskTypes[job.task_type ?? ''] ?? '历史任务'},
          {key:'period',label:'采集日期',children:job.period_key ?? job.month ?? '-'},
          {key:'status',label:'状态',children:costStatusTag(job.display_status ?? job.status)},
          {key:'executor',label:'执行人',children:job.executor_name?.trim() || '-'},
          {key:'count',label:'执行次数',children:job.attempt_count ?? job.attempts?.length ?? 0},
          {key:'result',label:'执行结果',children:collectionResult(job)},
          ...(remainingDates?.length ? [{key:'remaining-dates',label:'仍缺日期',children:remainingDates.join('、'),span:'filled' as const}] : []),
          ...(job.reconciliation ? [
            {key:'previous-total',label:'原金额',children:displayAmount(job.reconciliation.previous_total)},
            {key:'check-total',label:'本次金额',children:displayAmount(job.reconciliation.total)},
            {key:'difference',label:'核对差额',children:displayAmount(job.reconciliation.difference ?? job.reconciliation.adjustment_amount)},
          ] : []),
          {key:'created',label:'创建时间',children:time(job.create_time)},
          {key:'first',label:'首次执行时间',children:time(job.first_started_at ?? job.attempts?.[0]?.started_at)},
          {key:'latest',label:'执行时间',children:time(isDailyFill ? job.batch_started_at : job.latest_started_at ?? job.attempts?.at(-1)?.started_at)},
          {key:'finished',label:'结束时间',children:time(job.finished_at)},
        ]} />
        {job.kind === 'batch' && !isDailyFill && <>
          {(job.scope_status && job.scope_status!=='complete') && job.status==='succeeded' && <Alert type="warning" showIcon title="本片已完成，申请范围仍未全部覆盖" description="请继续查看延期、尚未到期和来源窗口外的期间；本片成功不代表全范围费用均已取得。" />}
          {job.requested_scope && <Descriptions column={1} items={[
            {key:'requested',label:'申请范围',children:job.requested_scope.scope==='all'?'全部实际可取历史（当前已知来源目标）':`${job.requested_scope.start_date} 至 ${job.requested_scope.end_date}（含结束日）`},
            {key:'actual',label:'本片实际期间及粒度',children:(job.periods ?? []).map(scopePeriodName).join('、') || '本片无已受理期间'},
          ]}/>}
          {(job.requested_scope && job.earlier_history_unknown) && <Alert type="info" showIcon title="账号费用发生起点仍未知，更早历史待评估" />}
          {!!job.not_due?.length && <Alert type="info" showIcon title="以下期间尚未到期" description={scopeList(job.not_due)} />}
          {!!job.outside_known_source_window?.length && <Alert type="warning" showIcon title="以下期间位于已知来源窗口外，历史发生情况未知" description={scopeList(job.outside_known_source_window)} />}
          {job.blocked_periods?.map(item=><Alert key={item.period_key} type="warning" showIcon title={`${item.period_key}：已达到自动补漏上限，请核查后人工重跑。`} />)}
          {!!job.deferred_periods?.length && <Alert type="warning" showIcon title="仍有期间等待本批次后续采集" description={scopeList(job.deferred_periods)} />}
          <Alert type="info" showIcon title={job.periods ? "父批次仅汇总期间结果，不产生执行尝试" : "父批次仅汇总账月结果，不产生执行尝试"} description="各期间独立提交；本片子任务成功不代表延期或未知范围已完成，失败期间可分别查看和重跑。" />
          {!!job.blocked_months?.length && <Alert type="warning" showIcon title="部分旧账月已达到自动补漏上限" description={`${job.blocked_months.map(item => item.month).join('、')}：请核查权限或历史可查范围，修复后手动重跑对应账月。`} />}
          {(job.deferred_months?.length ?? 0)>0 && <Alert type="warning" showIcon title={`仍有 ${job.deferred_months!.length} 个账月等待本批次后续采集`} description={job.deferred_months!.join('、')} />}
          <Space orientation="vertical" size={8}>{job.children?.map(child => <Space key={child.id} wrap>
            <span>{child.period_key ?? child.month}{child.granularity==='day' ? '（单日）' : ''}</span>{costStatusTag(child.status)}<span>{child.error_code ?? ''}</span>
            <Button aria-label={child.period_key ? `查看期间 ${child.period_key}` : `查看账月 ${child.month}`}  onClick={() => onRerun(child.id)}>{child.granularity==='day' ? '查看期间':'查看账月'}</Button>
          </Space>)}</Space>
        </>}
        {job.kind !== 'batch' && (job.status==='failed' || (!job.task_type && job.status==='succeeded')) && <Form layout="vertical">
          <Form.Item label="重跑原因"><Select aria-label="重跑原因" value={reason} disabled={busy || !canRerun} onChange={setReason} style={{maxWidth:320}} options={[{value:'after_fix',label:'已修复失败原因'},{value:'refresh_result',label:'重新获取该期间最新结果'}]} /></Form.Item>
          <Button aria-label="人工重跑" loading={busy} disabled={!canRerun} onClick={() => void rerun()}>人工重跑</Button>
        </Form>}
        {error && <Alert type="error" showIcon title={error} />}
        {(job.kind !== 'batch' || isDailyFill) && <div className="tencent-cost-job-history-action">
          <Button autoFocus={view === 'detail'} aria-label="执行历史" icon={<ArrowRightOutlined aria-hidden />} iconPlacement="end"
            onClick={() => setView('history')}>执行历史</Button>
        </div>}
      </Space>
    </div>
  </div>;
}

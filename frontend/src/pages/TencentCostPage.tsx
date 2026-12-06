import { useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Card, DatePicker, Form, Modal, Select, Space, Switch } from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import { ReloadOutlined } from '@ant-design/icons';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { TencentCostTableCard } from '../components/TencentCostTableCard';
import { TencentTime } from '../components/tencentPresentation';
import { TencentCostJobDetail, costJobReason, costStatusTag, costStatuses, type CostJob } from '../components/TencentCostJobDetail';
import { query, request } from '../services/http';
import { useResource } from '../services/useResource';
import type { TencentAccount } from './TencentAccountsPage';

interface CostConfig { revision:number; is_enabled:boolean; reconcile_day:number; latest_eligible_month:string }
const types: Record<string,string> = {daily:'每日采集',monthly:'每月核对',manual:'手工采集'};
const options = (values:Record<string,string>) => Object.entries(values).map(([value,label])=>({value,label}));

function CostAccountPanel({account}:{account:TencentAccount}) {
  const base = `/admin/api/tencent/accounts/${account.id}`;
  const config = useResource<CostConfig>(base+'/cost-config',true);
  const [page,setPage] = useState(1);
  const [type,setType] = useState<string>();
  const [status,setStatus] = useState<string>();
  const jobs = useResource<CostJob[]>(base+'/cost-jobs'+query({collection:'true',page,page_size:10,task_type:type,status}),true);
  const [jobId,setJobId] = useState<string | null>(null);
  const detail = useResource<CostJob>(jobId ? '/admin/api/tencent/cost-jobs/'+jobId : null,true);
  const [open,setOpen] = useState(false);
  const [start,setStart] = useState('');
  const [end,setEnd] = useState('');
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState('');
  const keys = useRef(new Map<string,string>());
  const { message } = App.useApp();
  const current=config.data;
  const writable=Boolean(current && account.is_enabled && !busy && !config.loading);
  const reloadJobs=jobs.reload, reloadDetail=detail.reload;
  useEffect(()=>{
    const timer=window.setInterval(()=>{
      if (document.visibilityState==='visible') { reloadJobs(); if (jobId) reloadDetail(); }
    },10000);
    return ()=>window.clearInterval(timer);
  },[jobId,reloadJobs,reloadDetail]);
  useEffect(()=>{
    if (jobs.data && typeof jobs.meta.total==='number') {
      const lastPage=Math.max(1,Math.ceil(jobs.meta.total/10));
      setPage(p=>Math.min(p,lastPage));
    }
  },[jobs.data,jobs.meta.total]);

  async function save(enabled:boolean,day:number) {
    if (!current) return;
    setBusy(true); setError('');
    try {
      await request(base+'/cost-config',{method:'PUT',body:{revision:current.revision,is_enabled:enabled,reconcile_day:day}});
      message.success('采集设置已保存'); config.reload(); jobs.reload();
    } catch (e) { setError(e instanceof Error ? e.message : '保存失败'); config.reload(); }
    finally { setBusy(false); }
  }

  const count=start && end && end>=start ? dayjs(end+'-01').diff(dayjs(start+'-01'),'month')+1 : 0;
  async function submit() {
    if (!count || !writable) return;
    const range=start+'/'+end;
    const key=keys.current.get(range) ?? crypto.randomUUID();
    keys.current.set(range,key); setBusy(true); setError('');
    try {
      const result=await request<CostJob[]>(base+'/collection-months',{method:'POST',body:{start_month:start,end_month:end,idempotency_key:key}});
      keys.current.delete(range); setOpen(false); setPage(1); setStatus(undefined); setType(undefined); jobs.reload();
      message.success(`已安排 ${result.data.length} 条手工采集任务`);
    } catch (e) { setError(e instanceof Error ? e.message : '补采提交失败，可再次提交同一范围'); }
    finally { setBusy(false); }
  }

  const columns: TableColumnsType<CostJob> = [
    {key:'type',title:'任务类型',fixed:'left',width:120,render:(_,job)=>types[job.task_type ?? ''] ?? '历史任务'},
    {key:'period',title:'账单日期或月份',width:160,render:(_,job)=>job.period_key ?? job.month ?? '-'},
    {key:'status',title:'状态',width:180,render:(_,job)=>costStatusTag(job.display_status ?? job.status)},
    {key:'result',title:'结果',width:260,render:(_,job)=>job.reconciliation ? (
        job.reconciliation.missing_days ? `原日账缺 ${job.reconciliation.missing_days} 天，整月 ${job.reconciliation.total} 元`
        : `核对差额 ${job.reconciliation.difference} 元`) : job.status==='succeeded' ? '已写入费用' : costJobReason(job.error_code)},
    {key:'time',title:'计划时间',width:180,render:(_,job)=><TencentTime value={job.scheduled_at} />},
    {key:'detail',title:'操作',fixed:'right',width:96,render:(_,job)=><Button type="link" onClick={()=>setJobId(job.id)}>详情</Button>},
  ];
  return <Space orientation="vertical" size={24} style={{width:'100%'}}>
    {error && !open && <Alert type="error" showIcon title={error} />}
    <Card title="自动采集设置"><ResourceState {...config}>{current && <>
      <Space wrap size={24}>
        <Space><span>自动采集</span><Switch aria-label="自动采集" checked={current.is_enabled} disabled={!writable}
          onChange={value=>void save(value,current.reconcile_day)} /></Space>
        <Space><span>每月对账日</span><Select aria-label="每月对账日" value={current.reconcile_day} disabled={!writable}
          options={Array.from({length:29},(_,i)=>({value:i+3,label:(i+3)+' 日'}))}
          onChange={value=>void save(current.is_enabled,value)} /></Space>
      </Space>
      <p className="secondary-text">每天北京时间 00:00 采集昨日费用。对账日 01:00 安排核对上月账单，等当天的每日采集成功或用完重试次数后再执行。</p>
      <p className="secondary-text">腾讯云成本分析在每月 2 日中午 12:00 后可查到上月完整费用，因此最早可选 3 日对账，默认也是 3 日。</p>
      <p className="secondary-text">如果当月没有所选日期，就在当月最后一天对账。例如选 31 日，2 月按 28 日（闰年 29 日），3 月按 31 日，4 月按 30 日。</p>
    </>}</ResourceState></Card>
    <TencentCostTableCard<CostJob> atPageEnd title="采集任务" rowKey="id" columns={columns}
      loading={jobs.loading} dataSource={jobs.data ?? []} scroll={{x:1000}}
      pagination={{current:page,pageSize:10,total:Number(jobs.meta.total ?? 0),showSizeChanger:false,onChange:setPage}}>
      <Space wrap style={{marginBottom:16}}>
        <Select allowClear aria-label="任务类型" placeholder="任务类型" style={{width:140}} options={options(types)}
          value={type} onChange={v=>{setType(v);setPage(1);}} />
        <Select allowClear aria-label="任务状态" placeholder="任务状态" style={{width:180}}
          options={options(Object.fromEntries(['pending','waiting_daily','waiting_previous','running','retry_wait','succeeded','failed','stopped'].map(k=>[k,costStatuses[k]])))}
          value={status} onChange={v=>{setStatus(v);setPage(1);}} />
        <Button type="primary" disabled={!writable} onClick={()=>{
          setStart(current!.latest_eligible_month);setEnd(current!.latest_eligible_month);setOpen(true);setError('');
        }}>补采历史账单</Button>
        <Button icon={<ReloadOutlined />} aria-label="刷新采集任务" onClick={jobs.reload} />
      </Space>
      {jobs.error && <Alert type="error" showIcon title={jobs.error.message} />}
    </TencentCostTableCard>
    <Modal centered title="补采历史账单" open={open} onCancel={()=>!busy && setOpen(false)}
      okText="开始补采" cancelText="取消" confirmLoading={busy} okButtonProps={{disabled:!count || !writable}} onOk={()=>void submit()}>
      <Form layout="vertical"><Space wrap align="start">
        {[{label:'起始月份',value:start,change:setStart},{label:'结束月份',value:end,change:setEnd}].map(field=>
          <Form.Item label={field.label} key={field.label}><DatePicker picker="month" aria-label={field.label} allowClear={false}
            value={field.value ? dayjs(field.value+'-01') : null} minDate={dayjs('1970-01-01')}
            maxDate={current ? dayjs(current.latest_eligible_month+'-01').endOf('month') : undefined}
            onChange={value=>value && field.change(value.format('YYYY-MM'))} /></Form.Item>)}
      </Space></Form>
      <p>{count ? `将创建 ${count} 条手工采集任务` : '结束月份须等于或晚于起始月份'}</p>
      {error && <Alert type="error" showIcon title={error} />}
    </Modal>
    <Modal centered title="采集任务详情" open={Boolean(jobId)} width={760} footer={null} onCancel={()=>setJobId(null)}>
      <ResourceState {...detail}>{detail.data && <TencentCostJobDetail key={jobId} job={detail.data} canRerun={account.is_enabled}
        onRerun={id=>{setJobId(id);jobs.reload();}} />}</ResourceState>
    </Modal>
  </Space>;
}

export function TencentCostPage() {
  const accounts = useResource<TencentAccount[]>('/admin/api/tencent/accounts');
  const [selected, setSelected] = useState<string | null>(null);
  const account = accounts.data?.find(item => item.id === selected) ?? accounts.data?.[0];
  return <PageHeader area="腾讯云管理" title="数据采集">
    <Space orientation="vertical" size={24} style={{width:'100%'}}>
      <Card><ResourceState {...accounts} empty={accounts.data?.length === 0}>
        <Form layout="vertical"><Form.Item label="腾讯云账号" style={{marginBottom:0}}><Select aria-label="腾讯云账号" value={account?.id} options={(accounts.data ?? []).map(item => ({value:item.id,label:`${item.alias}（${item.uin}）${item.is_enabled ? '' : ' · 已停用'}`}))} onChange={setSelected} style={{width:'100%',maxWidth:480}} /></Form.Item></Form>
      </ResourceState></Card>
      {account && <CostAccountPanel key={account.id} account={account} />}
    </Space>
  </PageHeader>;
}
export default TencentCostPage;

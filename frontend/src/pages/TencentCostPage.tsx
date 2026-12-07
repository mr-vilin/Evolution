import { useEffect, useRef, useState } from 'react';
import { Alert, App, Button, Card, DatePicker, Form, Modal, Pagination, Radio, Select, Space, Switch, theme } from 'antd';
import type { TableColumnsType } from 'antd';
import dayjs from 'dayjs';
import { ReloadOutlined, SwapOutlined } from '@ant-design/icons';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { TencentCostTableCard } from '../components/TencentCostTableCard';
import { CopyValue } from '../components/CopyValue';
import { TableActionButton } from '../components/TableActionButton';
import { TencentTime } from '../components/tencentPresentation';
import { TencentCostJobDetail, costExecutionStatuses, collectionResult, costStatusTag, costTaskTypes, type CostJob } from '../components/TencentCostJobDetail';
import { query, request } from '../services/http';
import { useResource } from '../services/useResource';
import type { TencentAccount } from './TencentAccountsPage';

interface CostConfig { revision:number; is_enabled:boolean; reconcile_day:number; latest_eligible_month:string }
type ConfigChange = { field: 'enabled'; value: boolean } | { field: 'day'; value: number };
const ACCOUNT_PAGE_SIZE = 5;
const accountLabel = (account: TencentAccount) => `${account.alias}（${account.uin}）${account.is_enabled ? '' : ' · 已停用'}`;
const types = costTaskTypes;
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
  const [configChange, setConfigChange] = useState<ConfigChange | null>(null);
  const [error,setError] = useState('');
  const keys = useRef(new Map<string,string>());
  const { message } = App.useApp();
  const { token } = theme.useToken();
  const current=config.data;
  const writable=Boolean(current && account.is_enabled && !busy && !config.loading);
  const reloadJobs = jobs.reload;
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') reloadJobs();
    }, 10000);
    return () => window.clearInterval(timer);
  }, [reloadJobs]);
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
    finally { setBusy(false); setConfigChange(null); }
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
    {key:'period',title:'采集日期',width:160,render:(_,job)=>job.period_key ?? job.month ?? '-'},
    {key:'status',title:'状态',width:180,render:(_,job)=>costStatusTag(job.display_status ?? job.status)},
    {key:'result',title:'执行结果',width:260,render:(_,job)=>collectionResult(job)},
    {key:'time',title:'执行时间',width:180,render:(_,job)=><TencentTime value={job.latest_started_at} />},
    {key:'detail',title:'操作',fixed:'right',width:96,render:(_,job)=><Button type="link" onClick={()=>setJobId(job.id)}>详情</Button>},
  ];
  return <Space orientation="vertical" size={24} style={{width:'100%'}}>
    {error && !open && <Alert type="error" showIcon title={error} />}
    <Card title="自动采集设置"><ResourceState {...config}>{current && <>
      <Space wrap size={24}>
        <Space><span>自动采集</span><Switch aria-label="自动采集" checked={current.is_enabled} disabled={!writable}
          onChange={value=>setConfigChange({field:'enabled',value})} /></Space>
        <Space><span>每月对账日</span><Select aria-label="每月对账日" value={current.reconcile_day} disabled={!writable}
          options={Array.from({length:29},(_,i)=>({value:i+3,label:(i+3)+' 日'}))}
          onChange={value=>{if (value !== current.reconcile_day) setConfigChange({field:'day',value});}} /></Space>
      </Space>
      <ul className="secondary-text" style={{ marginBlock: '16px 0', paddingInlineStart: 20 }}>
        <li><strong>执行时间</strong>：每日 00:00 采集昨日费用；对账日 01:00 核对上月账单（待当日采集完成后执行）。</li>
        <li><strong>可选范围</strong>：因腾讯云成本分析在每月 2 日中午 12:00 后方可查询上月完整费用，对账日最早可选 3 日。</li>
        <li><strong>对账日规则</strong>：若当月对账日无所选日期，则按当月最后一天执行。例如设为 31 日，则 2 月为 28 日（闰年 29 日）、3 月为 31 日、4 月为 30 日。</li>
      </ul>
    </>}</ResourceState></Card>
    <Modal centered title={configChange?.field === 'enabled' ? (configChange.value ? '开启自动采集' : '关闭自动采集') : '修改对账日'}
      open={Boolean(configChange)} okText="确定" cancelText="取消" confirmLoading={busy}
      closable={!busy} mask={{closable:!busy}} keyboard={!busy} cancelButtonProps={{disabled:busy}}
      okButtonProps={{disabled:!writable}} onCancel={()=>{if (!busy) setConfigChange(null);}}
      onOk={()=>{
        if (!current || !configChange || !writable) return;
        void (configChange.field === 'enabled' ? save(configChange.value,current.reconcile_day) : save(current.is_enabled,configChange.value));
      }}>
      {configChange?.field === 'enabled' ? (
        configChange.value ? <p>确认开启 {accountLabel(account)} 的自动采集？系统将按计划采集费用，并补排符合条件的任务。</p>
          : <p>确认关闭 {accountLabel(account)} 的自动采集？已排队或等待重试的自动任务将停止，正在执行的一次可继续完成，手工采集仍可使用。</p>
      ) : configChange && current && <p>确认将 {accountLabel(account)} 的每月对账日从 {current.reconcile_day} 日改为 {configChange.value} 日？已生成的核对任务沿用原计划，后续按新日期安排。</p>}
    </Modal>
    <TencentCostTableCard<CostJob> atPageEnd title="采集任务" rowKey="id" columns={columns}
      loading={jobs.loading} dataSource={jobs.data ?? []} scroll={{x:1000}}
      pagination={{current:page,pageSize:10,total:Number(jobs.meta.total ?? 0),showSizeChanger:false,onChange:setPage}}>
      <Space wrap style={{marginBottom:16}}>
        <Select allowClear aria-label="任务类型" placeholder="任务类型" style={{width:140}} options={options(types)}
          value={type} onChange={v=>{setType(v);setPage(1);}} />
        <Select allowClear aria-label="任务状态" placeholder="任务状态" style={{width:180}}
          options={options(costExecutionStatuses)}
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
    <Modal centered title={<Space size={8} wrap><span>采集任务详情</span>{jobId && <CopyValue value={jobId} label="任务 ID" />}</Space>} open={Boolean(jobId)} width={1140} footer={null}
      styles={{header:{borderBottom:`1px solid ${token.colorBorderSecondary}`,paddingBottom:16,marginBottom:16}}} onCancel={()=>setJobId(null)}>
      <ResourceState {...detail}>{detail.data && <TencentCostJobDetail key={jobId} job={detail.data} account={account} canRerun={account.is_enabled}
        onRerun={id=>{setJobId(id);jobs.reload();}} />}</ResourceState>
    </Modal>
  </Space>;
}

export function TencentCostPage() {
  const accounts = useResource<TencentAccount[]>('/admin/api/tencent/accounts');
  const [selected, setSelected] = useState<string | null>(null);
  const [switchOpen, setSwitchOpen] = useState(false);
  const [draftAccount, setDraftAccount] = useState<string | null>(null);
  const [accountPage, setAccountPage] = useState(1);
  const rows = accounts.data ?? [];
  const account = rows.find(item => item.id === selected) ?? rows[0];
  const currentPage = Math.min(accountPage, Math.max(1, Math.ceil(rows.length / ACCOUNT_PAGE_SIZE)));
  const accountsUnavailable = accounts.loading || accounts.error || !account;
  return <PageHeader className="tencent-cost-page" area="腾讯云管理" title="数据采集" subTitle={!accountsUnavailable && (
    <span className="tencent-cost-account-heading">
      <span className="tencent-cost-account-name" title={accountLabel(account)}>账号：{accountLabel(account)}</span>
      <TableActionButton tooltip="切换账号" aria-label="切换账号" icon={<SwapOutlined />} size="small" onClick={()=>{
        setDraftAccount(account.id);
        setAccountPage(Math.floor(rows.findIndex(item=>item.id===account.id) / ACCOUNT_PAGE_SIZE)+1);
        setSwitchOpen(true);
      }} />
    </span>
  )}>
    <Space orientation="vertical" size={24} style={{width:'100%'}}>
      {accountsUnavailable && <Card><ResourceState {...accounts} empty={!account}>{null}</ResourceState></Card>}
      {account && <CostAccountPanel key={account.id} account={account} />}
    </Space>
    <Modal centered title="切换腾讯云账号" open={switchOpen} okText="确定" cancelText="取消"
      onCancel={()=>setSwitchOpen(false)} okButtonProps={{disabled:!rows.some(item=>item.id===draftAccount)}}
      onOk={()=>{setSelected(draftAccount);setSwitchOpen(false);}}>
      <Radio.Group aria-label="腾讯云账号" value={draftAccount} onChange={event=>setDraftAccount(event.target.value)} style={{width:'100%'}}>
        <Space orientation="vertical" size={16} style={{width:'100%'}}>
          {rows.slice((currentPage-1)*ACCOUNT_PAGE_SIZE,currentPage*ACCOUNT_PAGE_SIZE).map(item=><Radio key={item.id} value={item.id}>{accountLabel(item)}</Radio>)}
        </Space>
      </Radio.Group>
      {rows.length > ACCOUNT_PAGE_SIZE && <Pagination current={currentPage} pageSize={ACCOUNT_PAGE_SIZE} total={rows.length} showSizeChanger={false}
        onChange={setAccountPage} align="end" style={{marginTop:24}} />}
    </Modal>
  </PageHeader>;
}
export default TencentCostPage;

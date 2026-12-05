import { useMemo, useState } from 'react';
import { Alert, App, Button, Form, Input, Modal, Space, Spin, Tag, Tooltip } from 'antd';
import type { TableColumnsType } from 'antd';
import { EditOutlined, EyeOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { TableActionButton } from '../components/TableActionButton';
import { TencentCostTableCard } from '../components/TencentCostTableCard';
import { useTencentSort, timeValue, TencentTime } from '../components/tencentPresentation';
import { ApiError, request } from '../services/http';
import { useResource } from '../services/useResource';
import { TencentCredentialFields } from './TencentCredentialFields';
import { TencentAccountMaintenance } from './TencentAccountMaintenance';
import { TencentBalanceModal } from './TencentBalancePage';
import { canQueryBalance, useTencentAccountBalances } from './useTencentAccountBalances';

export interface TencentAccount {
  id: string; uin: string; alias: string; secret_id_masked: string | null; secret_key_masked: string | null; revision: number; credential_revision: number;
  is_enabled: boolean; verification_status: string; verified_at: string; create_time: string; update_time: string;
}
interface AccountForm { uin: string; alias: string; secret_id: string; secret_key: string }

const PAGE_SIZE = 20;

function AccountBalance({ account, balance, onRetry }: {
  account: TencentAccount;
  balance: string | null | undefined;
  onRetry: () => void;
}) {
  if (!canQueryBalance(account)) return '-';
  if (balance === undefined) return <Spin size="small" aria-label={`正在获取余额（${account.uin}）`} />;
  if (balance === null) {
    return <Space size={4}>
      <span>余额获取失败</span>
      <Tooltip title="重试余额查询">
        <Button type="text" size="small" aria-label={`重试余额查询（${account.uin}）`} icon={<ReloadOutlined />} onClick={onRetry} />
      </Tooltip>
    </Space>;
  }
  const amount = `${balance} 元`;
  return <span
    title={amount}
    style={{ display: 'block', color: 'var(--app-accent)', textOverflow: 'ellipsis', overflow: 'hidden', whiteSpace: 'nowrap' }}
  >{amount}</span>;
}

export function TencentAccountsPage() {
  const accounts = useResource<TencentAccount[]>('/admin/api/tencent/accounts');
  const { message } = App.useApp();
  const [form] = Form.useForm<AccountForm>();
  const [open, setOpen] = useState(false);
  const [balanceAccountId, setBalanceAccountId] = useState<string>();
  const [editing, setEditing] = useState<TencentAccount | null>(null);
  const [maintenanceNotice, setMaintenanceNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; text: string } | null>(null);
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const sorting=useTencentSort<TencentAccount>({verified:row=>timeValue(row.verified_at),created:row=>timeValue(row.create_time)},()=>setPage(1));
  const filtered = useMemo(() => (accounts.data ?? []).filter(row => !search || `${row.alias} ${row.uin}`.includes(search)), [accounts.data,search]);
  const rows=sorting.rows(filtered);
  const currentPage = Math.min(page, Math.max(1, Math.ceil(rows.length / PAGE_SIZE)));
  const visibleAccounts = rows.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);
  const { balances, retry } = useTencentAccountBalances(accounts.data, visibleAccounts);
  async function submit(register: boolean) {
    let values: AccountForm;
    try { values = await form.validateFields(register ? undefined : ['uin', 'secret_id', 'secret_key']); } catch { return; }
    setBusy(true); setFeedback(null);
    try {
      const body = register ? values : { uin: values.uin, secret_id: values.secret_id, secret_key: values.secret_key };
      await request(register ? '/admin/api/tencent/accounts' : '/admin/api/tencent/accounts/validate', { method:'POST', body });
      if (register) {
        message.success('账号已验证并登记'); setOpen(false); form.resetFields(); accounts.reload(); setPage(1);
      } else setFeedback({type:'success',text:'凭据归属验证通过，可登记账号'});
    } catch (error) {
      const text = error instanceof Error ? error.message : '操作失败，请重试';
      setFeedback({type:'error',text});
      if (error instanceof ApiError && ['TENCENT_ACCOUNT_MISMATCH','TENCENT_ACCOUNT_EXISTS'].includes(error.code)) form.setFields([{name:'uin',errors:[text]}]);
    } finally { setBusy(false); }
  }
  const columns: TableColumnsType<TencentAccount> = [
    {
      key: 'alias', title: '昵称', dataIndex: 'alias', fixed: 'left', width: 160,
      render: (_, row) => <>
        <div title={row.alias} style={{ textOverflow: 'ellipsis', overflow: 'hidden', whiteSpace: 'nowrap' }}>{row.alias}</div>
        <div style={{ fontSize: 12, lineHeight: '20px' }}>
          <AccountBalance account={row} balance={balances.get(row.id)} onRetry={() => retry(row.id)} />
        </div>
      </>,
    },
    { key:'uin',title:'主账号ID',dataIndex:'uin',width:160 },
    { title:'Secret ID',dataIndex:'secret_id_masked',width:160 },
    { title:'Secret Key',dataIndex:'secret_key_masked',width:160 },
    { key:'status',title:'状态',render:(_,row) => <Tag color={row.is_enabled && row.verification_status === 'verified' ? 'success' : 'default'}>{row.is_enabled ? row.verification_status === 'verified' ? '已验证 / 启用' : '待验证' : '已停用'}</Tag>,width:150 },
    { key:'verified',...sorting.column('verified'),title:'验证时间',dataIndex:'verified_at',render:value => <TencentTime value={value} />,width:190 },
    { key:'created',...sorting.column('created'),title:'登记时间',dataIndex:'create_time',render:value => <TencentTime value={value} />,width:190 },
    { key:'actions',title:'操作',fixed:'right',width:96,render:(_,row) => <Space size={8}><TableActionButton tooltip="实时余额" aria-label="实时余额" icon={<EyeOutlined />} disabled={!canQueryBalance(row)} onClick={() => setBalanceAccountId(row.id)} /><Tooltip title="维护账号"><Button type="text" aria-label="维护账号" icon={<EditOutlined />} onClick={() => setEditing(row)} /></Tooltip></Space> },
  ];
  return <PageHeader area="腾讯云管理" title="账号管理" description="登记各自独立的腾讯云账号，分别查看费用和实时余额。">
    {maintenanceNotice && <Alert type="warning" showIcon title={maintenanceNotice} style={{marginBottom:16}} />}
    <TencentCostTableCard<TencentAccount> title="腾讯云账号列表" showTable={!accounts.loading && !accounts.error && !!accounts.data?.length} rowKey="id" columns={columns} dataSource={rows} onChange={sorting.onChange} scroll={{x:1186}} pagination={{current:currentPage,pageSize:PAGE_SIZE,onChange:setPage,showSizeChanger:false}}>
      <div style={{display:'flex',justifyContent:'space-between',gap:8,flexWrap:'wrap',marginBottom:16,minWidth:0}}>
        <Space><Button type="primary" aria-label="登记账号" icon={<PlusOutlined />} onClick={() => {setFeedback(null);setOpen(true);}}>登记账号</Button><Button aria-label="刷新" icon={<ReloadOutlined />} onClick={() => {accounts.reload();}}>刷新</Button></Space>
        <Input.Search aria-label="搜索账号" placeholder="搜索昵称或主账号ID" allowClear value={search} onChange={event => {setSearch(event.target.value);setPage(1);}} style={{width:260,maxWidth:'100%',minWidth:0,flex:'0 1 260px'}} />
      </div>
      <ResourceState {...accounts} empty={!accounts.data?.length}>
        <span />
      </ResourceState>
    </TencentCostTableCard>
    <Modal title="登记腾讯云账号" centered open={open} onCancel={() => {if(!busy) {form.resetFields();setOpen(false);}}} mask={{closable:!busy}} closable={!busy} footer={<Space><Button disabled={busy} onClick={() => {form.resetFields();setOpen(false);}}>取消</Button><Button loading={busy} onClick={() => void submit(false)}>验证归属</Button><Button type="primary" loading={busy} onClick={() => void submit(true)}>验证并登记</Button></Space>}>
        <Form form={form} disabled={busy} layout="vertical" onValuesChange={() => setFeedback(null)}>
          <Form.Item name="uin" label="主账号ID" rules={[{required:true,message:'请输入主账号ID'},{pattern:/^[1-9][0-9]{0,31}$/,message:'主账号ID须为 1 至 32 位数字，首位不能为 0'}]}><Input maxLength={32} placeholder="请输入主账号ID" autoComplete="off" /></Form.Item>
          <Form.Item name="alias" label="昵称" rules={[{required:true,whitespace:true,message:'请输入昵称'},{max:128,message:'昵称不能超过128字'}]}><Input maxLength={128} placeholder="例如：生产业务账号" /></Form.Item>
          <TencentCredentialFields />
        </Form>
      {feedback && <Alert showIcon type={feedback.type} title={feedback.text} />}
    </Modal>
    <TencentBalanceModal accountId={balanceAccountId} onClose={() => setBalanceAccountId(undefined)} />
    {editing && <TencentAccountMaintenance account={editing} onReload={() => {setEditing(null);accounts.reload();}} onCancel={() => setEditing(null)} onSaved={warning => {setMaintenanceNotice(warning ?? '');setEditing(null);accounts.reload();}} />}
  </PageHeader>;
}

export default TencentAccountsPage;

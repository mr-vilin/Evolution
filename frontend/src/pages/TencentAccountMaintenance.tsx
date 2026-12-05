import { useState } from 'react';
import { Alert, App, Button, Form, Input, Modal, Switch } from 'antd';
import { ApiError, request } from '../services/http';
import { TencentCredentialFields } from './TencentCredentialFields';
import type { TencentAccount } from './TencentAccountsPage';

interface MaintenanceForm { alias: string; is_enabled: boolean; secret_id?: string; secret_key?: string }

export function TencentAccountMaintenance({ account, onCancel, onSaved, onReload }: {
  account: TencentAccount; onCancel: () => void; onSaved: (warning?:string) => void; onReload?: () => void;
}) {
  const [form] = Form.useForm<MaintenanceForm>();
  const { message } = App.useApp();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [stale, setStale] = useState(false);
  async function save() {
    if (busy || stale) return;
    let values: MaintenanceForm;
    try { values = await form.validateFields(); } catch { return; }
    const body: { revision: number; alias?: string; is_enabled?: boolean; secret_id?: string; secret_key?: string } = {revision:account.revision};
    if (values.alias.trim() !== account.alias) body.alias = values.alias.trim();
    if (values.is_enabled !== account.is_enabled) body.is_enabled = values.is_enabled;
    if (values.secret_id && values.secret_key) {
      body.secret_id = values.secret_id;
      body.secret_key = values.secret_key;
    }
    if (Object.keys(body).length === 1) {setError('请先修改需要维护的内容'); return;}
    setBusy(true); setError('');
    try {
      const result = await request<TencentAccount>(`/admin/api/tencent/accounts/${encodeURIComponent(account.id)}`, {
        method: 'PATCH', body,
      });
      const verification = result.meta.verification as {auxiliary_readiness?:string} | undefined;
      if (verification?.auxiliary_readiness === 'not_ready') {
        onSaved('凭据轮换成功；辅助账单仍在准备中，后续成本采集会单独核验就绪状态。');
      } else {message.success('账号维护已保存'); onSaved();}
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '维护失败，请重试');
      if (reason instanceof ApiError) {
        if (['TENCENT_ACCOUNT_CONFLICT','TENCENT_CAPABILITY_CHANGED','NETWORK_ERROR','INVALID_RESPONSE'].includes(reason.code)) setStale(true);
        if (reason.code === 'TENCENT_ACCOUNT_MISMATCH' || reason.code === 'TENCENT_PERMISSION_DENIED') {
          form.setFields([{name:'secret_id',errors:[reason.message]}]);
        }
      }
    } finally { setBusy(false); }
  }
  return <Modal title="维护腾讯云账号" centered open onCancel={() => {if (!busy) onCancel();}} onOk={() => void save()}
    okText="保存维护" cancelText="取消" confirmLoading={busy} okButtonProps={{disabled:stale}} cancelButtonProps={{disabled:busy}} mask={{closable:!busy}} closable={!busy}>
    <Alert type="info" showIcon title="停用将阻止新的余额查询和成本执行" description="停用前的在途结果将被隔离，重新启用也不会恢复旧执行资格。已保存的费用和尝试历史保留。" style={{marginBottom:16}} />
    <Form form={form} name="tencent-maintenance" layout="vertical" initialValues={{alias:account.alias,is_enabled:account.is_enabled}} disabled={busy}>
      <Form.Item label="主账号ID"><Input aria-label="主账号ID" value={account.uin} readOnly /></Form.Item>
      <Form.Item name="alias" label="昵称" rules={[{required:true,whitespace:true,message:'请输入昵称'},{max:128,message:'昵称不能超过128字'}]}><Input maxLength={128} /></Form.Item>
      <TencentCredentialFields current={account} />
      <Form.Item name="is_enabled" label="账号总开关" valuePropName="checked"><Switch checkedChildren="启用" unCheckedChildren="停用" /></Form.Item>
    </Form>
    {error && <Alert type="error" showIcon title={error} action={stale ? <Button onClick={onReload ?? onCancel}>刷新账号后重新维护</Button> : undefined} />}
  </Modal>;
}

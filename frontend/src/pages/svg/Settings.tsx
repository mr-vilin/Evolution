import { useState } from 'react';
import { Alert, Button, Input, Modal, Popconfirm, Select, Space, Switch, Table, Tag, Typography } from 'antd';
import { ResourceState } from '../../components/ResourceState';
import { request } from '../../services/http';
import { useResource } from '../../services/useResource';

export const base = '/admin/api/svg-inspections';
export interface Sender { id: number; name: string; account: string | null; active: boolean; key_mask: string | null }
interface Prompt { version: number; text: string }
type Props = { close: () => void; saved: () => void };

export function PromptEditor({ close, saved }: Props) {
  const prompt = useResource<Prompt>(base + '/prompt');
  const [draft, setDraft] = useState<string>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const text = draft ?? prompt.data?.text ?? '';
  async function save() {
    if (!prompt.data || pending) return;
    setPending(true);
    try {
      await request(base + '/prompt', { method: 'PUT', body: { version: prompt.data.version, text: text.trim() } });
      saved();
      close();
    } catch (e) {
      setError((e as Error).message);
      setPending(false);
    }
  }
  return <Modal centered open title="检测提示词" width={680} onCancel={close}
    okText="保存并启用" onOk={save} confirmLoading={pending} closable={!pending}
    cancelButtonProps={{ disabled: pending }}
    okButtonProps={{ disabled: !prompt.data || !text.trim() || text.trim() === prompt.data.text }}>
    <ResourceState {...prompt}>
      <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        <Alert type="info" showIcon title={prompt.data?.version
          ? '当前版本 V' + prompt.data.version + '。修改只影响后续收件，历史记录沿用原版本。'
          : '首次保存后，将自动检测所有待配置的收件。'} />
        <label htmlFor="svg-prompt">画面合格标准</label>
        <Input.TextArea id="svg-prompt" value={text} onChange={event => setDraft(event.target.value)}
          placeholder="填写需要检查的画面内容、判定条件，以及有参考图时的对比要求"
          maxLength={12000} showCount autoSize={{ minRows: 8, maxRows: 15 }} />
        <Typography.Text type="secondary">模型会收到待检画面和可选参考图，自动整理结论、依据和问题清单。</Typography.Text>
        {error && <Alert type="error" title={error} />}
      </Space>
    </ResourceState>
  </Modal>;
}

export function Senders({ close, saved }: Props) {
  const senders = useResource<Sender[]>(base + '/senders', true);
  const [editing, setEditing] = useState<Sender>();
  const [name, setName] = useState('');
  const [account, setAccount] = useState('');
  const [pending, setPending] = useState(false);
  const [issued, setIssued] = useState<Sender & { key: string }>();
  const [error, setError] = useState('');
  function edit(row?: Sender) {
    setEditing(row);
    setName(row?.name ?? '');
    setAccount(row?.account ?? '');
    setError('');
  }
  const invalid = !name.trim() || !account.trim();
  const duplicate = senders.data?.some(row => row.id !== editing?.id && row.name.toLowerCase() === name.trim().toLowerCase());
  async function change(action?: 'rotate' | 'revoke', sender?: Sender) {
    if (pending || (!action && (invalid || duplicate))) return;
    setPending(true);
    setError('');
    try {
      const path = action ? '/' + sender!.id + '/' + action : editing ? '/' + editing.id : '';
      const { data } = await request<Sender & { key?: string }>(base + '/senders' + path, {
        method: !action && editing ? 'PATCH' : 'POST',
        body: action ? undefined : { name: name.trim(), account: editing?.account ? undefined : account.trim() },
      });
      if (data.key) setIssued({ ...data, key: data.key });
      edit();
      senders.reload();
      saved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  }
  function operations(row: Sender) {
    return <Space size={8} className="svg-key-actions">
      <Button disabled={pending} type="link" onClick={() => edit(row)}>{row.account ? '编辑' : '补录'}</Button>
      <Popconfirm title={row.active ? '确认重新生成？原 API KEY 将立即失效。' : '重新生成 API KEY 并启用？'}
        disabled={pending || !!editing || !row.account} onConfirm={() => change('rotate', row)}>
        <Button disabled={pending || !!editing || !row.account} type="link">重新生成</Button>
      </Popconfirm>
      {row.active && <Popconfirm title="停用后，该系统将无法上传。确认停用？" onConfirm={() => change('revoke', row)}>
        <Button disabled={pending || !!editing} type="link" danger>停用</Button>
      </Popconfirm>}
    </Space>;
  }
  function mask(row: Sender) {
    return row.key_mask ? <code>{row.key_mask}</code> : <Typography.Text type="secondary">下次调用后显示</Typography.Text>;
  }
  function state(row: Sender) {
    return <Tag color={row.active ? 'success' : 'default'}>{row.active ? '启用' : '已停用'}</Tag>;
  }
  return <Modal centered open title="API KEY管理" width={issued ? 540 : 920} closable={!pending && !issued}
    onCancel={() => { if (!pending && !issued) close(); }}
    footer={issued ? <Button type="primary" onClick={() => setIssued(undefined)}>已保存</Button>
      : <Button disabled={pending} onClick={close}>关闭</Button>}>
    {issued ? <>
      <Alert showIcon type="warning" title={issued.name + ' 的完整 API KEY 仅显示一次，请立即复制保存。'} />
      <Typography.Paragraph copyable style={{ marginTop: 16, overflowWrap: 'anywhere' }}>{issued.key}</Typography.Paragraph>
    </> : <div className="svg-key-body">
      <Typography.Paragraph type="secondary">账号保存后不可修改。重新生成或停用后，原 API KEY 立即失效。</Typography.Paragraph>
      <div className="svg-key-form">
        <label>发送方名称<Input maxLength={80} value={name} disabled={pending} placeholder="请输入唯一名称"
          status={duplicate ? 'error' : undefined} onChange={e => setName(e.target.value)} /></label>
        <label>发送方账号<Input maxLength={191} value={account} disabled={pending || !!editing?.account}
          placeholder="请输入发送方账号" onChange={e => setAccount(e.target.value)} /></label>
        <Space>
          <Button type="primary" disabled={invalid || duplicate || pending} onClick={() => change()}>
            {editing ? '保存修改' : '生成 API KEY'}
          </Button>
          {editing && <Button disabled={pending} onClick={() => edit()}>取消</Button>}
        </Space>
      </div>
      {duplicate && <Alert showIcon type="error" title="发送方名称已存在" />}
      {error && <Alert showIcon type="error" title={error} />}
      <ResourceState {...senders} loading={senders.loading && !senders.data}>
        <div className="svg-key-list">
          {senders.data?.map(row => <div key={row.id} className="svg-key-card">
            <div><strong>{row.name}</strong> {state(row)}</div>
            <div>账号　{row.account || '待补录'}</div>
            <div>API KEY　{mask(row)}</div>
            {operations(row)}
          </div>)}
          {!senders.data?.length && <Typography.Text type="secondary">暂无 API KEY</Typography.Text>}
        </div>
        <Table<Sender> className="svg-key-table" size="small" rowKey="id" pagination={false} dataSource={senders.data ?? []}
          scroll={{ x: 788, y: '36vh' }} columns={[
            { title: '发送方名称', dataIndex: 'name', key: 'name', width: 144, ellipsis: true },
            { title: '发送方账号', key: 'account', ellipsis: true, render: (_, row) => row.account || '待补录' },
            { title: 'API KEY', key: 'mask', width: 154, render: (_, row) => mask(row) },
            { title: '状态', key: 'status', width: 82, align: 'center', render: (_, row) => state(row) },
            { title: '操作', key: 'actions', width: 216, align: 'center', render: (_, row) => operations(row) },
          ]} />
      </ResourceState>
    </div>}
  </Modal>;
}

interface Group { chat_id: string; name: string }
interface GroupConfig { version: string; chat_id: string | null; name: string | null }

export function GroupEditor({ close }: Pick<Props, 'close'>) {
  const config = useResource<GroupConfig>(base + '/feishu-group');
  const [enabled, setEnabled] = useState<boolean>();
  const [selected, setSelected] = useState<string>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const active = enabled ?? !!config.data?.chat_id;
  const groups = useResource<Group[]>(active ? base + '/feishu-groups' : null);
  const target = active ? selected ?? config.data?.chat_id : null;
  async function save() {
    if (pending || !config.data || (active && !target)) return;
    setPending(true);
    try {
      await request(base + '/feishu-group', { method: 'PUT', body: { version: config.data.version, chat_id: target } });
      close();
    } catch (e) {
      setError((e as Error).message);
      setPending(false);
    }
  }
  return <Modal centered open title="配置飞书群" width={500} onCancel={() => { if (!pending) close(); }}
    okText="保存配置" onOk={save} confirmLoading={pending} cancelButtonProps={{ disabled: pending }}
    okButtonProps={{ disabled: !config.data || target === config.data.chat_id || (active && !target) }}>
    <ResourceState {...config}>
      <Space orientation="vertical" size={16} style={{ width: '100%' }}>
        <Space>异常通知<Switch aria-label="异常通知" checked={active} disabled={pending} onChange={setEnabled} /></Space>
        <Typography.Text type="secondary">仅在不合格、待复核或最终检测失败时通知。群卡片包含发送方、账号、检测时间、检测报告和可用的 SVG 预览图。</Typography.Text>
        {active && <>
          <div>接收群聊</div>
          <Select aria-label="接收群聊" style={{ width: '100%' }} value={target ?? undefined}
            onChange={setSelected} placeholder="请选择飞书群" loading={groups.loading} disabled={pending} showSearch={{ optionFilterProp: 'label' }}
            options={groups.data?.map(g => ({ value: g.chat_id, label: g.name + ' · ' + g.chat_id.slice(-6) }))}
            labelRender={({ label }) => label || config.data?.name} notFoundContent="没有可选群聊" />
          <Typography.Text type="secondary">请先将当前飞书应用机器人加入目标群，再刷新群列表。</Typography.Text>
          <Button onClick={groups.reload} loading={groups.loading}>刷新群列表</Button>
          {groups.error && <Alert type="error" title={groups.error.message} />}
        </>}
        {error && <Alert showIcon type="error" title={error} />}
      </Space>
    </ResourceState>
  </Modal>;
}

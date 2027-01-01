import { useState } from 'react';
import { Alert, Button, Input, Modal, Popconfirm, Space, Tag, Typography } from 'antd';
import { ResourceState } from '../../components/ResourceState';
import { request } from '../../services/http';
import { useResource } from '../../services/useResource';

export const base = '/admin/api/svg-inspections';
export interface Sender { id: number; name: string; active: boolean }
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
  const [name, setName] = useState('');
  const [pending, setPending] = useState(false);
  const [issued, setIssued] = useState<{ name: string; key: string }>();
  const [error, setError] = useState('');
  async function change(action = '') {
    if (pending) return;
    setPending(true);
    setError('');
    try {
      const { data } = await request<Sender & { key?: string }>(base + '/senders' + action, {
        method: 'POST', body: action ? undefined : { name: name.trim() },
      });
      if (data.key) setIssued({ name: data.name, key: data.key });
      if (!action) setName('');
      senders.reload();
      saved();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPending(false);
    }
  }
  return <Modal centered open title="发送方管理" width={640} closable={!pending && !issued}
    onCancel={() => { if (!pending && !issued) close(); }}
    footer={issued ? <Button type="primary" onClick={() => setIssued(undefined)}>已保存</Button>
      : <Button disabled={pending} onClick={close}>关闭</Button>}>
    {issued ? <>
      <Alert showIcon type="warning" title={issued.name + ' 的上传 Key 仅显示一次，请立即复制保存。'} />
      <Typography.Paragraph copyable style={{ marginTop: 16, overflowWrap: 'anywhere' }}>{issued.key}</Typography.Paragraph>
    </> : <>
      <Typography.Paragraph type="secondary">每个系统使用独立 Key，仅可上传文件。轮换或停用后，原 Key 立即失效。</Typography.Paragraph>
      <Space.Compact style={{ width: '100%', marginBottom: 16 }}>
        <Input maxLength={80} aria-label="发送方名称" placeholder="发送方名称" value={name}
          onChange={e => setName(e.target.value)} />
        <Button type="primary" disabled={!name.trim() || pending} onClick={() => change()}>生成 Key</Button>
      </Space.Compact>
      {error && <Alert showIcon type="error" title={error} />}
      <ResourceState {...senders} empty={!senders.data?.length}>
        <div style={{ maxHeight: '50vh', overflowY: 'auto' }}>
          {senders.data?.map(row => <div key={row.id} className="svg-sender">
            <span>{row.name} <Tag color={row.active ? 'success' : 'default'}>{row.active ? '启用' : '已停用'}</Tag></span>
            <Space>
              <Popconfirm title={row.active ? '确认轮换？原 Key 将立即失效。' : '为该发送方生成新 Key 并启用？'}
                onConfirm={() => change('/' + row.id + '/rotate')}>
                <Button disabled={pending} type="link">{row.active ? '轮换' : '重新生成'}</Button>
              </Popconfirm>
              {row.active && <Popconfirm title="停用后，该系统将无法上传。确认停用？"
                onConfirm={() => change('/' + row.id + '/revoke')}>
                <Button disabled={pending} type="link" danger>停用</Button>
              </Popconfirm>}
            </Space>
          </div>)}
        </div>
      </ResourceState>
    </>}
  </Modal>;
}

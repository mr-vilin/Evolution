import { useEffect, useState } from 'react';
import { Alert, Button, Descriptions, Image, Modal, Space, Spin, Tabs, Tag } from 'antd';
import { LeftOutlined, RightOutlined } from '@ant-design/icons';
import { ResourceState } from '../../components/ResourceState';
import { formatTableTime } from '../../components/SyncPresentation';
import { request } from '../../services/http';
import { useResource } from '../../services/useResource';
import { base } from './Settings';

export const labels = {
  waiting: '待配置', queued: '排队中', running: '检测中', pass: '合格', fail: '不合格', review: '待复核', error: '检测失败',
};
const colors = { waiting: 'default', queued: 'processing', running: 'processing', pass: 'success',
  fail: 'error', review: 'warning', error: 'default' };

export interface RecordItem {
  inspection_id: string;
  sender: string;
  account: string | null;
  checked_at: string | null;
  notice_status: 'pending' | 'sent' | 'failed' | 'cancelled' | null;
  file_name: string;
  sent_at: string;
  received_at: string;
  status: keyof typeof labels;
  has_preview: boolean;
  has_reference: boolean;
  expired: boolean;
  reason: string | null;
  issues: string[];
  prompt_version: number | null;
  prompt?: string;
  model: string;
}

export function Result({ status }: Pick<RecordItem, 'status'>) {
  return <Tag color={colors[status]}>{labels[status]}</Tag>;
}

export function processing(item: RecordItem) {
  return item.status === 'running' || item.status === 'queued' || (item.status === 'waiting' && !item.has_preview);
}

function Source({ url }: { url: string }) {
  const [text, setText] = useState('');
  const [failure, setFailure] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    fetch(url, { credentials: 'include', signal: controller.signal }).then(res => {
      if (!res.ok || !res.headers.get('content-type')?.startsWith('text/plain')) throw new Error();
      return res.text();
    }).then(setText).catch(() => { if (!controller.signal.aborted) setFailure(true); });
    return () => controller.abort();
  }, [url]);
  if (failure) return <Alert type="error" title="源码读取失败，请刷新后重试" />;
  return text ? <pre className="svg-source">{text}</pre> : <Spin />;
}

function Picture({ name, src }: { name: string; src: string }) {
  const [failed, setFailed] = useState(false);
  return <figure>
    <figcaption>{name}</figcaption>
    <div className="svg-frame">
      {failed ? '图片加载失败' : <Image src={src} alt={name} onError={() => setFailed(true)} />}
    </div>
  </figure>;
}

interface Props {
  id: string;
  close: () => void;
  previous?: () => void;
  next?: () => void;
  reload: () => void;
}
export function Inspection({ id, close, previous, next, reload }: Props) {
  const path = base + '/' + id;
  const detail = useResource<RecordItem>(path, true);
  const row = detail.data;
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (row && (processing(row) || row.notice_status === 'pending') && !detail.loading) {
      const timer = setTimeout(detail.reload, 4000);
      return () => clearTimeout(timer);
    }
  }, [row, detail.loading, detail.reload]);
  async function retry() {
    setBusy(true);
    setError('');
    try {
      await request(path + '/retry', { method: 'POST' });
      detail.reload();
      reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return <Modal open centered width={1040} title="检测详情" onCancel={close}
    footer={<Space wrap>
      <Button disabled={!previous} icon={<LeftOutlined />} onClick={previous}>上一张</Button>
      <Button disabled={!next} icon={<RightOutlined />} onClick={next}>下一张</Button>
      {row?.status === 'error' && !row.expired && <Button type="primary" loading={busy} onClick={retry}>重试检测</Button>}
      <Button onClick={close}>关闭</Button>
    </Space>}>
    <ResourceState {...detail} loading={!row && detail.loading}>
      {row && <div className="svg-detail">
        <div className="svg-inspection-layout">
          <Tabs items={[
            { key: 'preview', label: row.has_reference ? '画面对照' : '画面预览',
              children: row.expired ? '文件已过期' : <div className="svg-images">
                {row.has_preview ? <Picture name="待检画面" src={path + '/files/preview'} />
                  : <div className="svg-frame">{row.status === 'error' ? '暂无预览' : '正在生成预览…'}</div>}
                {row.has_reference && <Picture name="参考图" src={path + '/files/reference'} />}
              </div> },
            { key: 'source', label: 'SVG 源码', children: row.expired ? '文件已过期' : <Source url={path + '/files/source'} /> },
            { key: 'prompt', label: '检测提示词' + (row.prompt_version ? ' V' + row.prompt_version : ''),
              children: <pre className="svg-source">{row.prompt || '尚未配置'}</pre> },
          ]} />
          <Descriptions size="small" bordered column={1} items={[
            { key: 'sender', label: '发送方', children: row.sender },
            { key: 'account', label: '账号', children: row.account || '-' },
            { key: 'sent', label: '发送时间', children: formatTableTime(row.sent_at) },
            { key: 'checked', label: '检测时间', children: row.checked_at ? formatTableTime(row.checked_at) : '-' },
            { key: 'status', label: '检测结果', children: <Result status={row.status} /> },
            { key: 'alert', label: '飞书群通知', children: row.notice_status
              ? { pending: '待发送', sent: '已发送', failed: '发送失败', cancelled: '已取消' }[row.notice_status] : '-' },
            { key: 'report', label: '检测报告', children:
              <div className="svg-detail-report">
                {row.reason || (row.status === 'waiting' ? '首次配置提示词后自动检测' : '-')}
                {row.issues.length > 0 && <ul>{row.issues.map((issue, i) => <li key={i}>{issue}</li>)}</ul>}
              </div> },
            { key: 'file', label: '文件名', children: row.file_name },
            { key: 'received', label: '接收时间', children: formatTableTime(row.received_at) },
            { key: 'model', label: '检测模型', children: row.model },
            { key: 'id', label: '收件编号', children: row.inspection_id },
          ]} />
        </div>
        {error && <Alert type="error" title={error} />}
      </div>}
    </ResourceState>
  </Modal>;
}

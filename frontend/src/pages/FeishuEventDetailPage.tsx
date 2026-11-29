import { useState } from 'react';
import { Link, useParams } from '@umijs/max';
import { Button, Card, Descriptions, Space, Table } from 'antd';
import { CopyValue } from '../components/CopyValue';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { eventTypes, FeishuEventConnectionStatus, FeishuEventStatus, type FeishuEventDetail } from '../components/FeishuEventPresentation';
import { formatTableTime } from '../components/SyncPresentation';
import { EventOrganizationChanges } from './LogsPage';
import { useResource } from '../services/useResource';

function eventTime(value: string | number | null | undefined) {
  if (value === undefined || value === null || value === '') return '-';
  const milliseconds = Number(value);
  if (!Number.isFinite(milliseconds)) return '-';
  const date = new Date(milliseconds);
  return Number.isNaN(date.getTime()) ? '-' : formatTableTime(date.toISOString());
}

const fieldNames: Record<string, string> = {
  name: '名称', job_title: '职位', department_ids: '所属部门', parent_department_id: '上级部门',
  orders: '部门归属及主部门', leader_user_id: '负责人', status: '状态', custom_attrs: '自定义字段',
  mobile: '手机号', email: '邮箱',
};
const methods: Record<string, string> = { event: '按事件更新', detail: '飞书详情回查', reconcile: '通讯录全量核对' };
function eventValue(value: unknown) {
  if (value === undefined) return '事件未提供';
  return typeof value === 'string' && value !== '' ? value : JSON.stringify(value);
}

export default function FeishuEventDetailPage() {
  const { id } = useParams<{ id: string }>();
  const resource = useResource<FeishuEventDetail>(id ? '/admin/api/sync/events/' + encodeURIComponent(id) : null, true);
  const [revision, setRevision] = useState(0);
  const event = resource.data;
  const payload = event ? JSON.stringify(event.payload, null, 2) : '';
  return <PageHeader className="sync-page" area="组织管理" title="飞书事件详情" description="查看飞书事件内容、处理结果及关联组织变更。"
    extra={<Space wrap><FeishuEventConnectionStatus /><Link to="/feishu-events">返回飞书事件</Link><Button onClick={() => { resource.reload(); setRevision(value => value + 1); }}>刷新</Button></Space>}>
    <ResourceState {...resource} loading={resource.loading && !event}>{event && <>
      <Card title="基本信息">
        <Descriptions column={{ xs: 1, md: 2, xl: 3 }} items={[
          { key: 'id', label: '事件 ID', children: <Space size={4}><span style={{ overflowWrap: 'anywhere' }}>{event.event_id}</span><CopyValue label="事件 ID" value={event.event_id} /></Space> },
          { key: 'type', label: '事件类型', children: eventTypes[event.event_type] ?? event.event_type },
          { key: 'type_code', label: '事件类型编码', children: event.event_type },
          { key: 'object', label: '对象 ID', children: event.object_id ? <Space size={4}>{event.object_id}<CopyValue label="对象 ID" value={event.object_id} /></Space> : '-' },
          { key: 'status', label: '处理状态', children: <FeishuEventStatus status={event.status} /> },
          { key: 'attempts', label: '尝试次数', children: event.attempts },
          { key: 'error', label: '错误编码', children: event.error_code || '-' },
          { key: 'event_time', label: '事件发生时间', children: eventTime(event.payload?.header?.create_time) },
          { key: 'received_at', label: '接收时间', children: formatTableTime(event.received_at) },
          { key: 'source', label: '历史来源', children: event.format_version === 2 ? '飞书逐事件记录' : '旧版收件箱摘要' },
          { key: 'method', label: '处理方式', children: methods[event.processing?.method ?? ''] ?? '-' },
          { key: 'committed_at', label: '本地生效时间', children: formatTableTime(event.processing?.committed_at) },
        ]} />
      </Card>
      {event.format_version === 2 && <div className="sync-section"><Card title="事件字段变化">
        <Table rowKey="field" size="small" dataSource={event.changes ?? []} pagination={false} columns={[
          { title: '字段', dataIndex: 'field', render: (field: string) => fieldNames[field] ?? field },
          { title: '事件前值', render: (_, row) => eventValue(row.before) },
          { title: '事件后值', render: (_, row) => eventValue(row.after) },
        ]} />
      </Card></div>}
      <div className="sync-section">
        <Card title="事件载荷" extra={<CopyValue label="事件载荷 JSON" value={payload} />}>
          <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', margin: 0 }}>{payload}</pre>
        </Card>
      </div>
      <div className="sync-section"><EventOrganizationChanges key={event.event_id + ':' + revision} eventId={event.event_id} /></div>
    </>}</ResourceState>
  </PageHeader>;
}

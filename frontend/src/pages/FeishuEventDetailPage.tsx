import { EventChanges } from '../components/EventChanges';
import { useState } from 'react';
import { Link, useParams } from '@umijs/max';
import { Card, Descriptions, Modal, Space, Tooltip } from 'antd';
import { FileTextOutlined, InfoCircleOutlined } from '@ant-design/icons';
import { CopyValue } from '../components/CopyValue';
import { EmployeeIdentity } from '../components/EmployeeIdentity';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { TableActionButton } from '../components/TableActionButton';
import { eventTypes, FeishuEventStatus, type FeishuEventDetail } from '../components/FeishuEventPresentation';
import { formatTableTime } from '../components/SyncPresentation';
import { useResource } from '../services/useResource';

function eventTime(value: string | number | null | undefined) {
  if (value === undefined || value === null || value === '') return '-';
  const date = new Date(Number(value));
  return Number.isNaN(date.getTime()) ? '-' : formatTableTime(date.toISOString());
}

const methods: Record<string, string> = { event: '按事件更新', detail: '飞书详情回查', reconcile: '通讯录全量核对' };

export default function FeishuEventDetailPage() {
  const { id } = useParams<{ id: string }>();
  const resource = useResource<FeishuEventDetail>(id ? '/admin/api/sync/events/' + encodeURIComponent(id) : null);
  const [payloadOpen, setPayloadOpen] = useState(false);
  const event = resource.data;
  const payload = event ? JSON.stringify(event.payload, null, 2) : '';
  const isEmployee = Boolean(event?.event_type.startsWith('contact.user.'));
  return <PageHeader className="sync-page feishu-event-detail" area="组织管理" title="飞书事件详情"
    subTitle={event && <Space size={4}><span>事件ID：{event.event_id}</span><CopyValue label="事件 ID" value={event.event_id} /></Space>}
    extra={<Link to="/feishu-events">返回飞书事件</Link>}>
    <ResourceState {...resource} loading={resource.loading && !event}>{event && <>
      <Card title="基本信息">
        <Descriptions column={{ xs: 1, sm: 1, md: 3 }} items={[
          { key: 'object', label: '对象', children: event.object_id ? <Space size={4}>
            {isEmployee && event.object_name ? <EmployeeIdentity name={event.object_name} avatar={event.object_avatar_url} />
              : event.object_name || event.object_id}<CopyValue label="对象 ID" value={event.object_id} /></Space> : '-' },
          { key: 'type', label: '事件类型', children: eventTypes[event.event_type] ?? event.event_type },
          { key: 'type_code', label: '事件类型编码', children: event.event_type },
          { key: 'status', label: '处理状态', children: <Space size={4}><FeishuEventStatus status={event.status} />
            {event.status === 'failed' && <Tooltip title={event.error_code || '未记录错误编码'} trigger={['hover', 'focus']}>
              <InfoCircleOutlined tabIndex={0} aria-label="查看错误编码" /></Tooltip>}</Space> },
          { key: 'method', label: '处理方式', children: methods[event.processing?.method ?? ''] ?? '-' },
          { key: 'attempts', label: '执行次数', children: event.attempts },
          { key: 'event_time', label: '发生时间', children: eventTime(event.payload.header?.create_time) },
          { key: 'received_at', label: '接收时间', children: formatTableTime(event.received_at) },
          { key: 'committed_at', label: '生效时间', children: formatTableTime(event.processing?.committed_at) },
        ]} />
      </Card>
      <div className="sync-section"><Card title="事件变化" extra={<TableActionButton size="small" tooltip="查看事件载荷"
        aria-label="查看事件载荷" icon={<FileTextOutlined />} onClick={() => setPayloadOpen(true)} />}>
        <EventChanges event={event} />
      </Card></div>
      <Modal centered title={<Space>事件载荷<CopyValue label="事件载荷 JSON" value={payload} /></Space>}
        width={900} open={payloadOpen} onCancel={() => setPayloadOpen(false)} footer={null}>
        <pre style={{ maxHeight: '65vh', overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{payload}</pre>
      </Modal>
    </>}</ResourceState>
  </PageHeader>;
}

import { useState } from 'react';
import { Link, useParams } from '@umijs/max';
import { Card, Descriptions, Modal, Space, Table, Tag, Tooltip } from 'antd';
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

const fieldNames: Record<string, string> = {
  name: '名称', job_title: '职位', department_ids: '所属部门', parent_department_id: '上级部门',
  orders: '部门归属及主部门', leaders: '负责人', order: '同级部门排序', status: '状态',
  custom_attrs: '自定义字段', mobile: '手机号', email: '邮箱', department_hrbps: '部门 HRBP',
  dotted_line_leader_user_ids: '虚线上级', user_id: '用户 ID', open_id: '开放 ID',
};
const methods: Record<string, string> = { event: '按事件更新', detail: '飞书详情回查', reconcile: '通讯录全量核对' };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => sameValue(v, b[i]));
  if (!isRecord(a) || !isRecord(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every(k => Object.hasOwn(b, k) && sameValue(a[k], b[k]));
}

function rawValue(value: unknown) {
  if (value === undefined) return '-';
  return typeof value === 'string' && value !== '' ? value : JSON.stringify(value);
}

type People = FeishuEventDetail['people'];
function personValue(value: unknown, people: People, kind: 'open_id' | 'user_id' = 'open_id') {
  const person = typeof value === 'string' ? people?.[kind]?.[value] : undefined;
  return person?.name ? <EmployeeIdentity name={person.name} avatar={person.avatar_url} /> : rawValue(value);
}

function eventValue(field: string, value: unknown, people: People, primaryId: unknown) {
  if (field === 'user_id') return personValue(value, people, 'user_id');
  if (field === 'open_id' || field === 'leader_user_id') return personValue(value, people);
  if (!Array.isArray(value) || !value.length) return rawValue(value);
  if (field === 'leaders') {
    const leaders = value.map(item => {
      const id = isRecord(item) ? item.leaderID ?? item.leader_id : item;
      const type = isRecord(item) ? item.leaderType ?? item.leader_type : undefined;
      return { value: id ?? item, primary: type === 1 || (type == null && typeof id === 'string' && id === primaryId) };
    });
    leaders.sort((a, b) => Number(b.primary) - Number(a.primary));
    return leaders.map((leader, i) => <div key={i} className="employee-name-cell">
      {personValue(leader.value, people)}
      {leader.primary && <Tag color="processing">主</Tag>}
    </div>);
  }
  if (field === 'dotted_line_leader_user_ids' || field === 'department_hrbps') {
    return value.map((item, i) => {
      if (!isRecord(item)) return <div key={i}>{personValue(item, people)}</div>;
      const openId = item.open_id;
      const userId = item.user_id;
      const useUserId = typeof userId === 'string' && (!openId || !people?.open_id?.[String(openId)]);
      return <div key={i}>{useUserId ? personValue(userId, people, 'user_id') : personValue(openId ?? item.union_id ?? item, people)}</div>;
    });
  }
  return rawValue(value);
}

export default function FeishuEventDetailPage() {
  const { id } = useParams<{ id: string }>();
  const resource = useResource<FeishuEventDetail>(id ? '/admin/api/sync/events/' + encodeURIComponent(id) : null);
  const [payloadOpen, setPayloadOpen] = useState(false);
  const event = resource.data;
  const payload = event ? JSON.stringify(event.payload, null, 2) : '';
  const body = event?.payload.event;
  const before = isRecord(body) && isRecord(body.old_object) ? body.old_object : {};
  const after = isRecord(body) && isRecord(body.object) ? body.object : {};
  const isEmployee = Boolean(event?.event_type.startsWith('contact.user.'));
  const rows = Object.keys(before).flatMap(field => {
    const previous = before[field];
    const next = Object.hasOwn(after, field) ? after[field] : undefined;
    if (sameValue(previous, next)) return [];
    if (field === 'custom_attrs') {
      const items = event?.changes?.filter(item => item.field.startsWith('custom_attrs.'));
      if (items?.length && items.every(item => Object.hasOwn(item, 'before'))) {
        return items.filter(item => !sameValue(item.before, item.after));
      }
    }
    return [{ field, before: previous, after: next }];
  });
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
        <Table rowKey="field" size="small" dataSource={rows} pagination={false} locale={{ emptyText: '暂无可展示的字段变化' }}
          columns={[
            { key: 'field', title: '字段', dataIndex: 'field', render: (field: string) =>
              field === 'leader_user_id' ? (isEmployee ? '直属上级' : '主负责人') : fieldNames[field] ?? field },
            { key: 'before', title: '事件前', render: (_, row) => eventValue(row.field, row.before, event.people, before.leader_user_id) },
            { key: 'after', title: '事件后', render: (_, row) => eventValue(row.field, row.after, event.people, after.leader_user_id) },
          ]} />
      </Card></div>
      <Modal centered title={<Space>事件载荷<CopyValue label="事件载荷 JSON" value={payload} /></Space>}
        width={900} open={payloadOpen} onCancel={() => setPayloadOpen(false)} footer={null}>
        <pre style={{ maxHeight: '65vh', overflow: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{payload}</pre>
      </Modal>
    </>}</ResourceState>
  </PageHeader>;
}

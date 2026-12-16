import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from '@umijs/max';
import { Button, DatePicker, Input, Select, Space, Tooltip } from 'antd';
import type { TableProps } from 'antd';
import { EyeOutlined, ReloadOutlined } from '@ant-design/icons';
import type { Dayjs } from 'dayjs';
import { EventChanges } from '../components/EventChanges';
import type { FeishuEventDetail } from '../components/FeishuEventPresentation';
import { AdaptiveTableCard } from '../components/AdaptiveTableCard';
import { EmployeeIdentity } from '../components/EmployeeIdentity';
import { CopyValue } from '../components/CopyValue';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { TableActionButton } from '../components/TableActionButton';
import { formatTableTime } from '../components/SyncPresentation';
import { eventDetailPath, eventStatuses, eventTypes, FeishuEventConnectionStatus, FeishuEventStatus, type FeishuEvent } from '../components/FeishuEventPresentation';
import { query } from '../services/http';
import { useResource } from '../services/useResource';

const pageSize = 20;

function ExpandedEvent({ id }: { id: string }) {
  const resource = useResource<FeishuEventDetail>('/admin/api/sync/events/' + encodeURIComponent(id));
  return <ResourceState {...resource}>{resource.data && <EventChanges event={resource.data} />}</ResourceState>;
}

export default function FeishuEventsPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const objectType = params.get('object_type');
  const objectId = params.get('object_id');
  const [eventType, setEventType] = useState<string>();
  const [status, setStatus] = useState<string>();
  const [time, setTime] = useState<[Dayjs, Dayjs] | null>(null);
  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(1);
  const [sortOrder, setSortOrder] = useState<'ascend' | 'descend' | null>(null);
  const resource = useResource<FeishuEvent[]>('/admin/api/sync/events' + query({
    page, limit: pageSize, event_type: eventType, status, keyword: keyword.trim(),
    object_type: objectType ?? undefined, object_id: objectId ?? undefined,
    received_after: time?.[0].toISOString(), received_before: time?.[1].toISOString(),
    sort: sortOrder === 'ascend' ? 'asc' : 'desc',
  }), true);
  const total = Number(resource.meta.total_count ?? 0);
  useEffect(() => {
    if (!resource.loading && resource.data && page > Math.max(1, Math.ceil(total / pageSize))) {
      setPage(Math.max(1, Math.ceil(total / pageSize)));
    }
  }, [resource.loading, resource.data, total, page]);
  const columns: TableProps<FeishuEvent>['columns'] = [
    { key: 'event_type', title: '事件名称', fixed: 'left', width: 200, render: (_, row) =>
      <Space size={4}><span>{eventTypes[row.event_type] ?? row.event_type}</span><CopyValue label="事件 ID" value={row.event_id} /></Space> },
    { key: 'object_id', title: '对象', width: 240, render: (_, row) => {
      if (!row.object_id) return '-';
      const name = row.object_name || row.object_id;
      return <div className="event-object-cell">
        {row.object_name && row.event_type.startsWith('contact.user.')
          ? <EmployeeIdentity name={row.object_name} avatar={row.object_avatar_url} />
          : <Tooltip title={name} trigger={['hover', 'focus']}><span tabIndex={0} className="event-object-name">{name}</span></Tooltip>}
        <CopyValue label="对象 ID" value={row.object_id} />
      </div>;
    } },
    { key: 'status', title: '处理状态', width: 120, dataIndex: 'status', render: value => <FeishuEventStatus status={value} /> },
    { key: 'attempts', title: '执行次数', width: 100, dataIndex: 'attempts' },
    { key: 'received_at', title: '接收时间', width: 180, dataIndex: 'received_at', sorter: true,
      sortOrder, sortDirections: ['ascend', 'descend'],
      render: value => <span className="sync-caption">{formatTableTime(value)}</span> },
    { key: 'actions', title: '操作', fixed: 'right', width: 96, render: (_, row) =>
      <TableActionButton tooltip="查看详情" aria-label="查看详情" size="small" icon={<EyeOutlined />} onClick={() => navigate(eventDetailPath(row.event_id))} /> },
  ];
  const showTable = !resource.error && Boolean(resource.data?.length);
  return <PageHeader className="sync-page sync-list-page" area="组织管理" title="飞书事件" description="查看已接收的飞书订阅事件及处理结果。">
    <AdaptiveTableCard<FeishuEvent> title={objectType ? (objectType === 'employee' ? '成员事件历史' : '部门事件历史') + (objectId ? ' · ' + objectId : '') : '事件记录'} headerExtra={<FeishuEventConnectionStatus />}
      rowKey="event_id" dataSource={resource.data ?? []} showTable={showTable} columns={columns}
      pagination={{ current: page, pageSize, total, showSizeChanger: false, onChange: setPage }}
      scroll={{ x: 984 }}
      expandable={{ expandedRowRender: (row, _index, _indent, expanded) => expanded && <ExpandedEvent id={row.event_id} /> }}
      onChange={(_, __, sorter, extra) => {
        if (extra.action !== 'sort' || Array.isArray(sorter)) return;
        setSortOrder(sorter.order ?? null);
        setPage(1);
      }}>
      <div className="sync-toolbar">
        <Space size={8} wrap>
          <Select aria-label="事件类型" allowClear placeholder="全部事件类型" style={{ width: 180 }} value={eventType}
            options={Object.entries(eventTypes).map(([value, label]) => ({ value, label }))} onChange={value => { setEventType(value); setPage(1); }} />
          <Select aria-label="处理状态" allowClear placeholder="全部处理状态" style={{ width: 145 }} value={status}
            options={Object.entries(eventStatuses).map(([value, item]) => ({ value, label: item.label }))} onChange={value => { setStatus(value); setPage(1); }} />
          <DatePicker.RangePicker aria-label="接收时间" placeholder={['开始时间', '结束时间']} showTime value={time}
            onChange={value => { setTime(value?.[0] && value?.[1] ? [value[0], value[1]] : null); setPage(1); }} />
          <Tooltip title="刷新"><Button icon={<ReloadOutlined />} aria-label="刷新事件" onClick={resource.reload} /></Tooltip>
        </Space>
        <Input.Search allowClear placeholder="搜索对象名称、事件 ID 或对象 ID" value={keyword} maxLength={191}
          onChange={event => { setKeyword(event.target.value); setPage(1); }} style={{ maxWidth: 280 }} />
      </div>
      {!showTable && <ResourceState {...resource} empty={!resource.data?.length}><span /></ResourceState>}
    </AdaptiveTableCard>
  </PageHeader>;
}

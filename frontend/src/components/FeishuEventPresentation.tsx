import { useEffect } from 'react';
import { Space, Tag, Tooltip } from 'antd';
import { useResource } from '../services/useResource';
import type { DepartmentItem } from './ChangeDepartments';
import { EventConnectionStatus, formatTableTime } from './SyncPresentation';

export const eventTypes: Record<string, string> = {
  'contact.user.created_v3': '成员新增',
  'contact.user.updated_v3': '成员变更',
  'contact.user.deleted_v3': '成员删除',
  'contact.department.created_v3': '部门新增',
  'contact.department.updated_v3': '部门变更',
  'contact.department.deleted_v3': '部门删除',
  'contact.scope.updated_v3': '通讯录权限范围变更',
};

export const eventStatuses: Record<string, { label: string; color: string }> = {
  queued: { label: '待处理', color: 'default' },
  succeeded: { label: '成功', color: 'success' },
  failed: { label: '失败', color: 'error' },
  superseded: { label: '已替代', color: 'default' },
  ignored_restored: { label: '恢复后忽略', color: 'default' },
};

export interface FeishuEvent {
  event_id: string;
  event_type: string;
  object_id: string | null;
  object_name?: string | null;
  object_avatar_url?: string | null;
  status: string;
  attempts: number;
  received_at: string;
  error_code: string | null;
}

export interface FeishuEventDetail extends FeishuEvent {
  department_change?: { before: DepartmentItem[]; after: DepartmentItem[] } | null;
  people?: Record<'user_id' | 'open_id', Record<string, { name: string; avatar_url?: string | null }>>;
  field_labels?: Record<string, string>;
  format_version?: number;
  changes?: { field: string; before?: unknown; after?: unknown }[];
  processing?: { method: string; committed_at?: string | null } | null;
  payload: { header?: { create_time?: string | number | null }; [key: string]: unknown };
}

export const eventDetailPath = (id: string) => '/feishu-events/' + encodeURIComponent(id);

export function FeishuEventStatus({ status }: { status: string }) {
  const item = eventStatuses[status];
  return <Tag variant="filled" color={item?.color}>{item?.label ?? status}</Tag>;
}

export function FeishuEventConnectionStatus() {
  const resource = useResource<{ connection?: { status: string; last_event_received_at?: string | null } }>('/admin/api/status', true);
  useEffect(() => {
    const timer = window.setInterval(resource.reload, 30000);
    return () => clearInterval(timer);
  }, [resource.reload]);
  const connection = resource.data?.connection;
  return <Space size={8} wrap>
    <span>飞书事件连接状态</span>
    {connection ? <Tooltip title={'最近事件接收时间：' + formatTableTime(connection.last_event_received_at)} trigger={['hover', 'focus']}>
      <span tabIndex={0}><EventConnectionStatus status={connection.status} /></span>
    </Tooltip> : <span>{resource.error ? '读取失败' : '-'}</span>}
  </Space>;
}

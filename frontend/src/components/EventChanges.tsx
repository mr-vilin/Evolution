import { UserOutlined } from '@ant-design/icons';
import { Avatar, Table } from 'antd';
import { ChangeDepartments } from './ChangeDepartments';
import { isRecord, leaderList, personValue, rawValue } from './ChangePeople';
import type { FeishuEventDetail } from './FeishuEventPresentation';
import { formatJoinTime } from './SyncPresentation';

type People = FeishuEventDetail['people'];

const memberStatusLabels: Record<string, string> = {
  is_exited: '退出企业', is_frozen: '账号冻结', is_unjoin: '未加入', is_resigned: '离职状态', is_activated: '账号激活',
};

function memberStatus(value: unknown, labels: FeishuEventDetail['field_labels']) {
  if (value == null) return '-';
  if (!isRecord(value)) return rawValue(value);
  const keys = [
    ...Object.keys(memberStatusLabels).filter(key => Object.hasOwn(value, key)),
    ...Object.keys(value).filter(key => !Object.hasOwn(memberStatusLabels, key)),
  ];
  if (!keys.length) return '-';
  return keys.map(key => {
    const name = labels && Object.hasOwn(labels, key) ? labels[key] :
      Object.hasOwn(memberStatusLabels, key) ? memberStatusLabels[key] : key;
    const flag = value[key];
    return <div key={key}>{name}：{flag === true ? '是' : flag === false ? '否' : rawValue(flag ?? undefined)}</div>;
  });
}

function customValue(value: unknown): string {
  if (Array.isArray(value)) return value.map(customValue).join('、') || '-';
  if (isRecord(value)) return customValue(value.option_value ?? value.text ?? value.name ?? value.option_id);
  return value == null || !String(value).trim() ? '-' : String(value);
}

function customAttributes(value: unknown, labels: FeishuEventDetail['field_labels']) {
  if (!Array.isArray(value) || !value.length) return '-';
  return value.map((item, index) => {
    if (!isRecord(item)) return <div key={index}>{customValue(item)}</div>;
    const id = typeof item.id === 'string' ? item.id : '';
    const name = labels?.[`custom_attrs.${id}`] || (typeof item.name === 'string' && item.name.trim()) || id || '未知字段';
    return <div key={index}>{name}：{customValue(item.value)}</div>;
  });
}

function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => sameValue(v, b[i]));
  if (!isRecord(a) || !isRecord(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every(k => Object.hasOwn(b, k) && sameValue(a[k], b[k]));
}

function isAvatarUrl(value: unknown): value is string {
  if (typeof value !== 'string' || value.length > 2048) return false;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && Boolean(url.hostname) && !url.username && !url.password;
  } catch {
    return false;
  }
}

function eventValue(field: string, value: unknown, people: People, primaryId: unknown, avatarAlt: string) {
  if (field === 'avatar') {
    const sources = isRecord(value) ? [value.avatar_72, value.avatar_240, value.avatar_640, value.avatar_origin] : [value];
    const src = sources.find(isAvatarUrl);
    return src ? <Avatar size={24} src={src} icon={<UserOutlined />} alt={avatarAlt} /> : '-';
  }
  if (field === 'user_id') return personValue(value, people, 'user_id');
  if (field === 'open_id') return personValue(value, people);
  if (field === 'leader_user_id') {
    const kind = typeof value === 'string' && people?.open_id?.[value] ? 'open_id' : 'user_id';
    return personValue(value, people, kind);
  }
  if (field === 'leaders') return leaderList(value, people, primaryId);
  if (!Array.isArray(value) || !value.length) return rawValue(value);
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

export function EventChanges({ event }: { event: FeishuEventDetail }) {
  const body = event.payload.event;
  const created = event.event_type === 'contact.user.created_v3' || event.event_type === 'contact.department.created_v3';
  const before = !created && isRecord(body) && isRecord(body.old_object) ? body.old_object : {};
  const after = isRecord(body) && isRecord(body.object) ? body.object : {};
  const member = event.event_type.startsWith('contact.user.');
  const fields = Object.keys(created ? after : before);
  const rows = fields.filter(field => !member || (field !== 'department_ids' && field !== 'orders')).flatMap(field => {
    const previous = Object.hasOwn(before, field) ? before[field] : undefined;
    const next = Object.hasOwn(after, field) ? after[field] : undefined;
    if (sameValue(previous, next)) return [];
    return [{ field, before: previous, after: next }];
  });
  if (member && event.department_change) rows.push({ field: 'departments', ...event.department_change });

  function value(row: (typeof rows)[number], side: 'before' | 'after') {
    if (member && row.field === 'join_time' && row[side] !== '') {
      return <span className="sync-caption">{formatJoinTime(row[side])}</span>;
    }
    if (member && row.field === 'status') return memberStatus(row[side], event.field_labels);
    if (row.field === 'custom_attrs') return customAttributes(row[side], event.field_labels);
    if (member && row.field === 'departments' && event.department_change) {
      return <ChangeDepartments departments={event.department_change[side]} accent={side === 'after'} />;
    }
    return eventValue(row.field, row[side], event.people, (side === 'before' ? before : after).leader_user_id,
      side === 'before' ? '事件前头像' : '事件后头像');
  }

  return <Table rowKey="field" size="small" dataSource={rows} pagination={false} locale={{ emptyText: '暂无可展示的字段变化' }}
          columns={[
            { key: 'field', title: '字段', dataIndex: 'field', render: (field: string) =>
              Object.hasOwn(event.field_labels ?? {}, field) ? event.field_labels![field] :
                member && field === 'status' ? '状态' :
                field === 'custom_attrs' ? '自定义字段' : field },
            { key: 'before', title: '事件前', render: (_, row) => value(row, 'before') },
            { key: 'after', title: '事件后', render: (_, row) => value(row, 'after') },
          ]} />;
}

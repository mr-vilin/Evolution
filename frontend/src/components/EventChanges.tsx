import { Table } from 'antd';
import { isRecord, leaderList, personValue, rawValue } from './ChangePeople';
import type { FeishuEventDetail } from './FeishuEventPresentation';

type People = FeishuEventDetail['people'];

function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => sameValue(v, b[i]));
  if (!isRecord(a) || !isRecord(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every(k => Object.hasOwn(b, k) && sameValue(a[k], b[k]));
}

function eventValue(field: string, value: unknown, people: People, primaryId: unknown) {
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
  const body = event?.payload.event;
  const before = isRecord(body) && isRecord(body.old_object) ? body.old_object : {};
  const after = isRecord(body) && isRecord(body.object) ? body.object : {};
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
  return <Table rowKey="field" size="small" dataSource={rows} pagination={false} locale={{ emptyText: '暂无可展示的字段变化' }}
          columns={[
            { key: 'field', title: '字段', dataIndex: 'field', render: (field: string) =>
              Object.hasOwn(event.field_labels ?? {}, field) ? event.field_labels![field] : field },
            { key: 'before', title: '事件前', render: (_, row) => eventValue(row.field, row.before, event.people, before.leader_user_id) },
            { key: 'after', title: '事件后', render: (_, row) => eventValue(row.field, row.after, event.people, after.leader_user_id) },
          ]} />;
}

import { Tag } from 'antd';
import { EmployeeIdentity } from './EmployeeIdentity';
import type { FeishuEventDetail } from './FeishuEventPresentation';

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function rawValue(value: unknown) {
  if (value === undefined) return '-';
  if (value === '') return <Tag variant="filled">空</Tag>;
  return typeof value === 'string' ? value : JSON.stringify(value);
}

type People = FeishuEventDetail['people'];
export function personValue(value: unknown, people: People, kind: 'open_id' | 'user_id' = 'open_id') {
  if (value == null || value === '') return '-';
  const person = typeof value === 'string' ? people?.[kind]?.[value] : undefined;
  return person?.name ? <EmployeeIdentity name={person.name} avatar={person.avatar_url} /> : rawValue(value);
}

export function leaderList(value: unknown, people: People, primaryId?: unknown) {
  if (value == null) return '-';
  if (!Array.isArray(value)) return rawValue(value);
  if (!value.length) return '-';
  const leaders = value.map(item => {
    const id = isRecord(item) ? item.leaderID ?? item.leader_id ?? item.user_id ?? item.open_id : item;
    const type = isRecord(item) ? item.leaderType ?? item.leader_type : undefined;
    const kind = isRecord(item) && item.user_id && !item.leaderID && !item.leader_id ? 'user_id' as const : 'open_id' as const;
    return { value: id ?? item, kind, primary: type === 1 || (type == null && typeof id === 'string' && id === primaryId) };
  });
  leaders.sort((a, b) => Number(b.primary) - Number(a.primary));
  return leaders.map((leader, i) => <div key={i} className="employee-name-cell">
    {personValue(leader.value, people, leader.kind)}
    {leader.primary && <Tag color="processing">主</Tag>}
  </div>);
}

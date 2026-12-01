import { Avatar, Space, Table, Tag } from 'antd';
import { UserOutlined } from '@ant-design/icons';
import { EmployeeIdentity } from './EmployeeIdentity';
import type { RawRecord } from './RawChangeDiff';

interface DepartmentItem { id: string; name: string; primary: boolean }
interface PersonSummary { name: string; avatar_url?: string | null }
interface Difference {
  field: string; label?: string; before: unknown; after: unknown;
  before_person?: PersonSummary; after_person?: PersonSummary;
}
export interface OrganizationChange {
  id: number;
  object_id: string;
  object_name: string;
  source?: string;
  action: string;
  actor: string;
  actor_avatar_url?: string;
  actor_is_user?: boolean;
  job_id?: string;
  event_id?: string;
  committed_at: string;
  changes: Difference[];
  department_change?: Difference | null;
  raw_records?: RawRecord[];
}

const fieldNames: Record<string, string> = {
  name: '名称', parent_id: '上级部门', leader_user_id: '负责人', status: '状态',
  primary_department_id: '主部门', departments: '部门', job_title: '职位', employee_no: '员工编号',
  email: '电子邮箱', mobile: '手机号', avatar_url: '头像', join_time: '入职时间',
  employee_type_name: '员工类型',
  permission_role_name: '权限角色', store_attribute_id: '门店属性 ID', store_attribute_name: '门店属性',
  is_frozen: '账号冻结', is_resigned: '离职状态', is_activated: '账号激活', is_exited: '退出企业',
  is_unjoin: '未加入', feishu_user_id: '飞书用户 ID', feishu_department_id: '飞书部门 ID',
  open_id: '飞书开放 ID', is_root: '组织根节点',
};

function displayValue(field: string, value: unknown): string {
  if (value === null || value === undefined || value === '') return '-';
  if (field === 'status') return value === 'active' ? '有效' : value === 'inactive' ? '失效' : String(value);
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (Array.isArray(value)) return value.map(item => displayValue(field, item)).join('、');
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function departmentValue(value: unknown, accent: boolean) {
  const departments = (value ?? []) as DepartmentItem[];
  if (!departments.length) return <span style={accent ? { color: 'var(--app-accent)' } : undefined}>-</span>;
  return <Space size={[8, 4]} separator={<span aria-hidden="true">/</span>} wrap>{departments.map(department => <Space key={department.id} size={4}>
    <span style={accent ? { color: 'var(--app-accent)' } : undefined}>{department.name}</span>
    {department.primary && <Tag variant="filled" style={accent ? { color: 'var(--app-primary)' } : undefined}>主部门</Tag>}
  </Space>)}</Space>;
}

export function ChangeDetails({ record }: { record: OrganizationChange }) {
  const rows = [...record.changes.filter(change => !change.field.startsWith('membership:') && change.field !== 'primary_department_id'),
    ...(record.department_change ? [record.department_change] : [])];
  const hiddenFields = new Set(['permission_role_id', 'employee_type_id', 'is_virtual_root']);
  const changes = rows.filter(change => !hiddenFields.has(change.field)
    && JSON.stringify(change.before) !== JSON.stringify(change.after));
  function value(difference: Difference, side: 'before' | 'after') {
    const current = difference[side];
    if (difference.field === 'departments') return departmentValue(current, side === 'after');
    if (difference.field === 'avatar_url' && typeof current === 'string' && current.trim()) {
      return <Avatar size={24} src={current} icon={<UserOutlined />} alt={side === 'before' ? '变更前头像' : '变更后头像'} />;
    }
    const person = side === 'before' ? difference.before_person : difference.after_person;
    if (difference.field === 'leader_user_id' && person) {
      return <span style={side === 'after' ? { color: 'var(--app-accent)' } : undefined}>
        <EmployeeIdentity name={person.name} avatar={person.avatar_url} />
      </span>;
    }
    return <span style={side === 'after' ? { color: 'var(--app-accent)' } : undefined}>
      {displayValue(difference.field, current)}
    </span>;
  }
  const fieldWidth = 180;
  const valueWidth = 220;
  return <Table<Difference> className="change-detail-table" size="small" rowKey="field" pagination={false}
    dataSource={changes} tableLayout="fixed" scroll={{ x: fieldWidth + valueWidth * 2 }}
    columns={[
      { title: '变更字段', width: fieldWidth, render: (_, difference) => difference.label ?? fieldNames[difference.field] ?? difference.field },
      { title: '变更前', width: valueWidth, render: (_, difference) => value(difference, 'before') },
      { title: '变更后', width: valueWidth, render: (_, difference) => value(difference, 'after') },
    ]} />;
}

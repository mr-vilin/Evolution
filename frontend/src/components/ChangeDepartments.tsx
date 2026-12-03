import { Space, Tag } from 'antd';

export interface DepartmentItem { id: string; name: string; primary: boolean }

export function ChangeDepartments({ departments, accent }: { departments: DepartmentItem[]; accent: boolean }) {
  const nameStyle = accent ? { color: 'var(--app-accent)' } : undefined;
  const tagStyle = accent ? { color: 'var(--app-primary)' } : undefined;
  if (!departments.length) return <span style={nameStyle}>-</span>;
  return <Space size={[8, 4]} separator={<span aria-hidden="true">/</span>} wrap>
    {departments.map(department => <Space key={department.id} size={4}>
      <span style={nameStyle}>{department.name}</span>
      {department.primary && <Tag variant="filled" style={tagStyle}>主部门</Tag>}
    </Space>)}
  </Space>;
}

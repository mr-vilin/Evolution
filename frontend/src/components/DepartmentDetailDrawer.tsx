import { Alert, Avatar, Button, Descriptions, Divider, Space, Tag, Tooltip, Typography, theme } from 'antd';
import type { DepartmentDetails, DepartmentPerson } from '../domain';
import { useResource } from '../services/useResource';
import { ResourceState } from './ResourceState';
import { DetailDrawer } from './DetailDrawer';
import { EmployeeIdentity } from './EmployeeIdentity';
import { EmployeeValue } from './EmployeeValue';
import { CopyValue } from './CopyValue';
import { personInitial } from './employeePresentation';

function DepartmentDetailResource({ departmentId }: { departmentId: string }) {
  const { token } = theme.useToken();
  const resource = useResource<DepartmentDetails>(`/admin/api/departments/${encodeURIComponent(departmentId)}/details`, false, 'department');
  const department = resource.data;
  const chat = useResource<{ chat_name: string | null; chat_owner: DepartmentPerson | null }>(department?.chat_id
    ? `/admin/api/departments/${encodeURIComponent(departmentId)}/chat?chat_id=${encodeURIComponent(department.chat_id)}` : null, false, 'chat');
  const chatEmpty = department?.chat_id ? (chat.error ? '暂无法读取' : '正在加载')
    : department?.chat_status === 'not_set' ? '未设置' : department?.chat_status === 'not_applicable' ? '不适用' : '待同步';
  return <ResourceState {...resource}>{department && <>
    <div className="employee-detail-heading">
      <Typography.Title level={5} style={{ margin: 0 }}>{department.name}</Typography.Title>
      <Tag color={department.status === 'active' ? 'success' : 'default'}>{department.status === 'active' ? '活跃' : '禁用'}</Tag>
    </div>
    <div className="department-leaders-row">
      <Typography.Text type="secondary" style={{ flex: 'none' }}>部门负责人</Typography.Text>
      <div className="department-leaders">{department.leaders.map(leader => <span key={leader.user_id} className="department-person-chip"
        style={{ background: token.colorFillSecondary, borderRadius: 9999 }}>
        <Avatar size={24} src={leader.avatar_url || undefined} alt={`${leader.name}的头像`} style={{ fontSize: 14 }}>{personInitial(leader.name)}</Avatar>
        <span style={{ overflowWrap: 'anywhere' }}>{leader.name}</span>
        <Tag color={leader.leader_type === 1 ? 'processing' : 'default'}>{leader.leader_type === 1 ? '部门主负责人' : '部门副负责人'}</Tag>
      </span>)}{!department.leaders.length && department.leaders_collected && <span>未设置</span>}{department.leaders_collected === false && <span>完整负责人待同步</span>}</div>
    </div>
    <Divider />
    <Descriptions column={1} colon={false} styles={{ label: { width: 96 }, content: { minWidth: 0, overflowWrap: 'anywhere' } }} items={[
      { key: 'id', label: '部门ID', children: <span className="detail-copy-value"><EmployeeValue value={department.feishu_department_id} /><CopyValue value={department.feishu_department_id} label="部门ID" /></span> },
      { key: 'parent', label: '上级部门', children: <Tooltip title={department.path.slice(0, -1).filter((_, index) => index > 0).join(' / ')}><span><EmployeeValue value={department.parent_name ?? department.parent_id} /></span></Tooltip> },
      { key: 'chat-id', label: '部门群 ID', children: department.chat_id
        ? <span className="detail-copy-value">{department.chat_id}<CopyValue value={department.chat_id} label="群id" /></span> : chatEmpty },
      { key: 'chat', label: '部门群名称', children: chat.data ? <EmployeeValue value={chat.data.chat_name} /> : chatEmpty },
      { key: 'owner', label: '部门群群主', children: chat.data
        ? <EmployeeIdentity name={chat.data.chat_owner?.name} avatar={chat.data.chat_owner?.avatar_url} /> : chatEmpty },
    ]} />
    {chat.error && <Space orientation="vertical" style={{ width: '100%', marginTop: 16 }}>
      <Alert type="warning" showIcon title={chat.error.message} />
      <Button onClick={chat.error.code === 'CHAT_BINDING_CHANGED' ? resource.reload : chat.reload}>重新读取</Button>
    </Space>}
  </>}</ResourceState>;
}

export function DepartmentDetailDrawer({ departmentId, onClose }: { departmentId?: string; onClose: () => void }) {
  return <DetailDrawer title="部门详情" open={Boolean(departmentId)} onClose={onClose}>
    {departmentId && <DepartmentDetailResource key={departmentId} departmentId={departmentId} />}
  </DetailDrawer>;
}

import { useState } from 'react';
import { Avatar, Button, Descriptions, Divider, Tag, Tooltip, Typography } from 'antd';
import { formatTime, type Employee } from '../domain';
import { useResource } from '../services/useResource';
import { ResourceState } from './ResourceState';
import { CopyUserId, EmployeeAccountStatus, EmployeeIdentity } from './EmployeeIdentity';
import { contactLabel, departmentName, departmentPath, employmentInfo, personInitial } from './employeePresentation';
import { EmployeeJobTitle, EmployeeMobile, EmployeeValue } from './EmployeeValue';
import { DetailDrawer } from './DetailDrawer';

function EmployeeDetail({ employee }: { employee: Employee }) {
  const [expanded, setExpanded] = useState(false);
  const former = employee.account_status?.is_resigned === true;
  const info = employmentInfo(employee);
  const departments = [...new Map((info?.departments ?? []).map(row => [row.id, row])).values()];
  const primary = departments.find(row => row.id === info?.primary_department_id);
  const primaryPath = primary ? departmentPath(primary) : info?.primary_department_id === '0' ? '本组织' : undefined;
  return <>
    <div className="employee-detail-heading">
      <Avatar size={56} src={employee.avatar_url || undefined} alt={`${employee.name}的头像`} style={{ fontSize: 14 }}>{personInitial(employee.name)}</Avatar>
      <Typography.Title level={5} style={{ margin: 0 }}>{employee.name}</Typography.Title>
      <EmployeeAccountStatus employee={employee} />
    </div>
    {!former && <div className="employee-primary-department"><Typography.Text type="secondary">主部门</Typography.Text>
      <EmployeeValue value={primaryPath} /></div>}
    <Divider />
    <Descriptions column={1} colon={false} styles={{ label: { width: 96 }, content: { minWidth: 0, overflowWrap: 'anywhere' } }} items={[
      { key: 'id', label: '用户ID', children: <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><EmployeeValue value={employee.user_id} /><CopyUserId employee={employee} /></span> },
      { key: 'seats', label: '席位', children: <EmployeeValue value={employee.seat_names?.join('、')} /> },
      { key: 'mobile', label: '手机号码', children: <EmployeeMobile value={contactLabel(employee, 'mobile')} /> },
      { key: 'email', label: '企业邮箱', children: <EmployeeValue value={contactLabel(employee, 'email')} /> },
      ...(former ? [
        { key: 'joined', label: '入职日期', children: <EmployeeValue value={contactLabel(employee, 'join_time')} /> },
        { key: 'former', children: <Typography.Title level={5}>离职前任职信息</Typography.Title> },
        { key: 'primary', label: '主部门', children: primaryPath ? <><Tag className="employee-former">原</Tag>{primaryPath}</> : <EmployeeValue /> },
      ] : []),
      { key: 'leader', label: '直属上级', children: <EmployeeIdentity name={info?.leader_name ?? info?.leader_user_id} avatar={former ? undefined : employee.leader_avatar_url} /> },
      { key: 'departments', label: '部门', children: <div>
        <div className="employee-detail-departments">
          {former && departments.length > 0 && <Tag className="employee-former">原</Tag>}
          {(expanded ? departments : departments.slice(0, 5)).map(row =>
            <Tooltip key={row.id} title={departmentPath(row)}><Tag tabIndex={0}>{departmentName(row)}</Tag></Tooltip>)}
          {!departments.length && <EmployeeValue />}
        </div>
        {departments.length > 5 && <Button type="link" className="employee-show-more" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
          {expanded ? '收起' : `查看更多（共 ${departments.length} 个）`}</Button>}
      </div> },
      { key: 'type', label: '成员类型', children: <EmployeeValue value={info?.employee_type_name || info?.employee_type_id} /> },
      ...(!former ? [{ key: 'joined', label: '入职日期', children: <EmployeeValue value={contactLabel(employee, 'join_time')} /> }] : []),
      { key: 'job', label: '职务', children: <EmployeeJobTitle employee={employee} /> },
      { key: 'store', label: '门店属性', children: <EmployeeValue value={info?.store_attribute_name || info?.store_attribute_id} /> },
      { key: 'role', label: '权限角色', children: <EmployeeValue value={info?.permission_role_name || info?.permission_role_id} /> },
      ...(former && employee.departure ? [
        { key: 'source', label: '资料来源', children: employee.departure.source === 'history' ? '历史变更记录' : '同步快照' },
        { key: 'detected', label: '系统检测时间', children: formatTime(employee.departure.detected_at) },
      ] : []),
    ]} />
  </>;
}

function EmployeeDetailResource({ employeeId }: { employeeId: string }) {
  const resource = useResource<Employee>(`/admin/api/employees/${encodeURIComponent(employeeId)}`);
  return <ResourceState {...resource}>{resource.data && <EmployeeDetail key={resource.data.id} employee={resource.data} />}</ResourceState>;
}

export function EmployeeDetailDrawer({ employeeId, onClose }: { employeeId?: string; onClose: () => void }) {
  return <DetailDrawer title="成员详情" open={Boolean(employeeId)} onClose={onClose}>
    {employeeId && <EmployeeDetailResource key={employeeId} employeeId={employeeId} />}
  </DetailDrawer>;
}

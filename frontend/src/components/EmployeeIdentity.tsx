import { Avatar, Button, Tag, Tooltip, theme } from 'antd';
import type { Employee } from '../domain';
import { EmployeeValue } from './EmployeeValue';
import { CopyValue } from './CopyValue';
import { personInitial } from './employeePresentation';

export function EmployeeIdentity({ name, avatar, onClick }: { name?: string | null; avatar?: string | null; onClick?: () => void }) {
  if (!name?.trim()) return <EmployeeValue />;
  const content = <><Avatar size={24} src={avatar || undefined} alt={`${name}的头像`}>{personInitial(name)}</Avatar><span className="employee-name">{name}</span></>;
  return <Tooltip title={name} trigger={['hover', 'focus']}>
    {onClick ? <Button type="link" className="employee-identity-button" style={{ border: 0 }} onClick={onClick}>
      <span className="employee-identity">{content}</span>
    </Button> : <span className="employee-identity" tabIndex={0}>{content}</span>}
  </Tooltip>;
}

export function CopyUserId({ employee }: { employee: Employee }) {
  return <CopyValue value={employee.user_id} label="用户ID" ariaLabel={`复制${employee.name}的用户ID`} />;
}

export function EmployeeAccountStatus({ employee }: { employee: Employee }) {
  const { token } = theme.useToken();
  const flags = employee.account_status ?? {};
  const states = [
    [flags.is_resigned === true, '已离职', token.colorTextSecondary],
    [flags.is_frozen === true, '已暂停', token.colorError],
    [flags.is_activated === true, '已激活', token.colorSuccess],
    [flags.is_activated === false, '未激活', token.colorWarning],
    [flags.is_unjoin === true, '未加入', token.colorWarning],
  ] as const;
  const status = states.find(([matches]) => matches);
  return <span className="employee-status-tags"><Tag variant="filled" color={status?.[2]}>{status?.[1] ?? '状态未知'}</Tag></span>;
}

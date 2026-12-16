import { Tag, Typography } from 'antd';
import type { Employee } from '../domain';
import { internationalMobileParts } from './employeePresentation';

/** 人员资料的空值统一展示；不改变接口中的缺失和可读性语义。 */
export function EmployeeValue({ value }: { value?: string | number | null }) {
  return value == null || (typeof value === 'string' && !value.trim())
    ? <Typography.Text type="secondary">-</Typography.Text>
    : <>{value}</>;
}

export function EmployeeJobTitle({ employee }: { employee: Employee }) {
  if (!employee.account_status?.is_resigned) return <EmployeeValue value={employee.job_title} />;
  const title = employee.departure?.job_title?.trim();
  return title && title !== '-' ? <><Tag className="employee-former">原</Tag>{title}</> : <EmployeeValue />;
}

export function EmployeeMobile({ value }: { value?: string | null }) {
  const parts = internationalMobileParts(value);
  if (!parts) return <EmployeeValue value={value} />;
  return <span className="employee-mobile">
    <span className="employee-mobile-prefix">{parts.callingCode}</span><span>{parts.number}</span>
  </span>;
}

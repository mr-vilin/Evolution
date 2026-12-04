import { Typography } from 'antd';
import { request } from '../services/http';
import { useResource } from '../services/useResource';
import { ResourceState } from './ResourceState';
import { FieldMappingForm } from './FieldMappingForm';

interface MappingSettings { employee_type_options?: Record<string, string> }
const path = '/admin/api/settings/custom-attrs';

export function EmployeeTypeSettings() {
  const resource = useResource<MappingSettings>(path);
  async function save(labels: Record<string, string>, previous: Record<string, string>) {
    const response = await request<MappingSettings>(path, { method: 'PUT', body: { employee_type_options: labels, previous_employee_type_options: previous } });
    return response.data.employee_type_options ?? labels;
  }
  return <ResourceState {...resource}>{resource.data && <>
    <Typography.Paragraph type="secondary">填写飞书返回的类型代码及显示名称。保存后在后续同步中生效，未配置的代码保留原值并标为待核实。</Typography.Paragraph>
    <FieldMappingForm labels={resource.data.employee_type_options ?? {}} keyLabel="类型代码" onSave={save} />
  </>}</ResourceState>;
}

import { useState } from 'react';
import { App, Typography } from 'antd';
import { request } from '../services/http';
import { useResource } from '../services/useResource';
import { ResourceState } from './ResourceState';

import { FieldMappingForm } from './FieldMappingForm';
interface MappingSettings { employee_type_options?: Record<string, string> }

export function EmployeeTypeSettings() {
  const resource = useResource<MappingSettings>('/admin/api/settings/custom-attrs');
  const { message } = App.useApp();
  const [saving, setSaving] = useState(false);

  async function save(labels: Record<string, string>) {
    setSaving(true);
    try {
      await request('/admin/api/settings/custom-attrs', {
        method: 'PUT',
        body: { employee_type_options: labels },
      });
      message.success('成员类型已保存，下次同步时更新成员显示名称');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败，请重试');
    } finally {
      setSaving(false);
    }
  }

  return <ResourceState {...resource}>{resource.data && <>
    <Typography.Paragraph type="secondary">沿用已保存的成员类型配置。填写飞书返回的类型代码及对应显示名称，保存后用于后续同步；未配置的代码保留原值并标为待核实。</Typography.Paragraph>
    <FieldMappingForm formName="employee-type-settings" labels={resource.data.employee_type_options ?? {}}
      keyLabel="类型代码" codeHint submitLabel="保存成员类型" saving={saving} onSave={save} />
  </>}</ResourceState>;
}

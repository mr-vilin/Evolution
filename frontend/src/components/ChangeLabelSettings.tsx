import { useState } from 'react';
import { App, Tabs } from 'antd';
import { FieldMappingForm } from './FieldMappingForm';
import { ResourceState } from './ResourceState';
import { request } from '../services/http';
import { useResource } from '../services/useResource';

function LabelGroup({ group }: { group: string }) {
  const path = '/admin/api/settings/change-field-labels/' + group;
  const resource = useResource<Record<string, string>>(path);
  const { message } = App.useApp();
  const [saving, setSaving] = useState(false);
  async function save(labels: Record<string, string>) {
    setSaving(true);
    try {
      await request(path, { method: 'PUT', body: { labels, previous: resource.data } });
      message.success('变更字段名称已保存');
      resource.reload();
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败，请重试');
    } finally { setSaving(false); }
  }
  return <ResourceState {...resource}>{resource.data && <FieldMappingForm formName={'change-labels-' + group}
    labels={resource.data} keyLabel="原始字段键" submitLabel="保存字段名称" saving={saving} onSave={save} />}</ResourceState>;
}

export function ChangeLabelSettings() {
  return <Tabs items={[
    { key: 'employee', label: '成员', children: <LabelGroup group="employee" /> },
    { key: 'department', label: '部门', children: <LabelGroup group="department" /> },
  ]} />;
}

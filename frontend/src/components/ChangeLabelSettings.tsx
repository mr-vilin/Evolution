import { useState } from 'react';
import { Segmented } from 'antd';
import { FieldMappingForm } from './FieldMappingForm';
import { ResourceState } from './ResourceState';
import { request } from '../services/http';
import { useResource } from '../services/useResource';

type Group = 'employee' | 'department';
const options: { value: Group; label: string }[] = [
  { value: 'employee', label: '成员字段' }, { value: 'department', label: '部门字段' },
];
type Labels = Record<string, string>;

function LabelGroup({ group }: { group: Group }) {
  const path = '/admin/api/settings/change-field-labels/' + group;
  const resource = useResource<Labels>(path);
  async function save(labels: Labels, previous: Labels, fieldOrder: string[], previousOrder: string[]) {
    const response = await request<Labels>(path, { method: 'PUT', body: { labels, previous, field_order: fieldOrder, previous_order: previousOrder } });
    return response.data;
  }
  return <ResourceState {...resource}>{resource.data &&
    <FieldMappingForm labels={resource.data} keyLabel="原始字段键" initialOrder={Array.isArray(resource.meta.field_order) ? resource.meta.field_order : Object.keys(resource.data)} onSave={save} />}
  </ResourceState>;
}

export function ChangeLabelSettings() {
  const [group, setGroup] = useState<Group>('employee');
  const [visitedDepartment, setVisitedDepartment] = useState(false);
  return <>
    <Segmented<Group> aria-label="映射对象" options={options} value={group} onChange={next => {
      setGroup(next);
      if (next === 'department') setVisitedDepartment(true);
    }} />
    <div className="config-mapping-panel" hidden={group !== 'employee'}><LabelGroup group="employee" /></div>
    {visitedDepartment && <div className="config-mapping-panel" hidden={group !== 'department'}><LabelGroup group="department" /></div>}
  </>;
}

import { useState } from 'react';
import { App, Button, Form, Input, Modal, Space } from 'antd';
import { ArrowDownOutlined, ArrowUpOutlined, CheckOutlined, CloseOutlined, DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons';
import { TableActionButton } from './TableActionButton';

type Labels = Record<string, string>;
function validateText(value: string, label: string, limit: number) {
  if (!value) return '请填写' + label;
  return Array.from(value).length > limit ? label + '最多 ' + limit + ' 个字符' : '';
}

interface Draft { original: string | null; code: string; name: string }
interface Props {
  labels: Labels;
  keyLabel: string;
  initialOrder?: string[];
  onSave: (next: Labels, previous: Labels, order: string[], previousOrder: string[]) => Promise<Labels>;
}

export function FieldMappingForm({ labels, keyLabel, initialOrder, onSave }: Props) {
  const { message } = App.useApp();
  const [saved, setSaved] = useState(labels);
  const [savedOrder, setSavedOrder] = useState(() => initialOrder ?? Object.keys(labels));
  const [sortDraft, setSortDraft] = useState<string[] | null>(null);
  const savedEntries = savedOrder.map((key): [string, string] => [key, saved[key]]);

  function move(index: number, step: number) {
    if (!sortDraft) return;
    const next = [...sortDraft];
    [next[index], next[index + step]] = [next[index + step], next[index]];
    setSortDraft(next);
  }

  const [draft, setDraft] = useState<Draft | null>(null);
  const [errors, setErrors] = useState({ code: '', name: '' });
  const [deleting, setDeleting] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  function edit(original: string | null) {
    setErrors({ code: '', name: '' });
    setDraft({ original, code: original ?? '', name: original === null ? '' : saved[original] });
  }

  async function persist(entries: [string, string][]) {
    setSaving(true);
    try {
      const order = entries.map(([key]) => key);
      const result = await onSave(Object.fromEntries(entries), saved, order, savedOrder);
      setSaved(result);
      setSavedOrder(initialOrder ? order : Object.keys(result));
      setSortDraft(null);
      setDraft(null);
      setDeleting(null);
      message.success('映射已保存');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败，请重试');
    } finally {
      setSaving(false);
    }
  }

  function saveDraft() {
    if (!draft) return;
    const code = draft.code.trim();
    const name = draft.name.trim();
    const duplicate = code !== draft.original && Object.prototype.hasOwnProperty.call(saved, code);
    const codeError = validateText(code, keyLabel, 191) || (duplicate ? keyLabel + '不能重复' : '');
    const nameError = validateText(name, '显示名称', 255);
    setErrors({ code: codeError, name: nameError });
    if (codeError || nameError) return;
    const row: [string, string] = [code, name];
    const entries = savedEntries;
    return persist(draft.original === null ? [...entries, row] : entries.map(entry => entry[0] === draft.original ? row : entry));
  }

  function editCell(field: 'code' | 'name', label: string) {
    if (!draft) return null;
    return <Form.Item validateStatus={errors[field] ? 'error' : undefined} help={errors[field] || undefined}>
      <Input aria-label={label} aria-invalid={Boolean(errors[field])} disabled={saving}
        value={draft[field]}
        onChange={event => setDraft({ ...draft, [field]: event.target.value })} />
    </Form.Item>;
  }

  const rowKeys: (string | null)[] = [...(sortDraft ?? savedOrder)];
  if (draft?.original === null) rowKeys.push(null);
  return <>
    <table className="config-mapping-table">
      <thead><tr><th scope="col">{keyLabel}</th><th scope="col">显示名称</th><th scope="col">操作</th></tr></thead>
      <tbody>
        {rowKeys.length === 0 && <tr><td colSpan={3}>暂无配置</td></tr>}
        {rowKeys.map((key, index) => {
          const editing = draft?.original === key;
          const target = key ?? '新增行';
          return <tr key={key === null ? 'new' : 'saved:' + key}>
            <td>{editing ? editCell('code', keyLabel) : key}</td>
            <td>{editing ? editCell('name', '显示名称') : key !== null && saved[key]}</td>
            <td><Space size={8}>
              {sortDraft ? <>
                <TableActionButton tooltip="上移" aria-label={'上移 ' + target} icon={<ArrowUpOutlined />} disabled={saving || index === 0} onClick={() => move(index, -1)} />
                <TableActionButton tooltip="下移" aria-label={'下移 ' + target} icon={<ArrowDownOutlined />} disabled={saving || index === rowKeys.length - 1} onClick={() => move(index, 1)} />
              </> : editing ? <>
                <TableActionButton tooltip="保存" aria-label={'保存 ' + target} icon={<CheckOutlined />} loading={saving} onClick={saveDraft} />
                <TableActionButton tooltip="取消" aria-label={'取消 ' + target} icon={<CloseOutlined />} disabled={saving} onClick={() => setDraft(null)} />
              </> : <>
                <TableActionButton tooltip="编辑" aria-label={'编辑 ' + target} icon={<EditOutlined />} disabled={!!draft || saving} onClick={() => edit(key)} />
                <TableActionButton tooltip="删除" aria-label={'删除 ' + target} icon={<DeleteOutlined />} danger disabled={!!draft || saving} onClick={() => setDeleting(key)} />
              </>}
            </Space></td>
          </tr>;
        })}
      </tbody>
    </table>
    <Space size={8} wrap>{sortDraft ? <>
      <Button disabled={saving} onClick={() => setSortDraft(null)}>取消排序</Button>
      <Button type="primary" loading={saving} onClick={() => persist(sortDraft.map(key => [key, saved[key]]))}>保存排序</Button>
    </> : <>
      <Button type="dashed" aria-label="新增一行" icon={<PlusOutlined />} disabled={!!draft || saving} onClick={() => edit(null)}>新增一行</Button>
      {initialOrder && <Button disabled={!!draft || saving || savedOrder.length < 2} onClick={() => setSortDraft(savedOrder)}>调整排序</Button>}
    </>}</Space>
    <Modal centered open={deleting !== null} title="删除映射" okText="删除" cancelText="取消"
      okButtonProps={{ danger: true }} confirmLoading={saving} cancelButtonProps={{ disabled: saving }}
      onCancel={() => { if (!saving) setDeleting(null); }}
      onOk={() => persist(savedEntries.filter(([key]) => key !== deleting))}>
      {deleting !== null && <>确认删除「{deleting}」对应的「{saved[deleting]}」？</>}
    </Modal>
  </>;
}

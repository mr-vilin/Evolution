import { Button, Form, Input, Space, Typography } from 'antd';

interface TypeRow { code: string; name: string }
interface Props {
  formName: string;
  labels: Record<string, string>;
  keyLabel: string;
  codeHint?: boolean;
  submitLabel: string;
  saving: boolean;
  onSave: (labels: Record<string, string>) => Promise<void>;
}

export function FieldMappingForm({ formName, labels, keyLabel, submitLabel, saving, onSave, codeHint }: Props) {
  return <Form name={formName} layout="vertical" disabled={saving}
      initialValues={{ rows: Object.entries(labels).map(([code, name]) => ({ code, name })) }}
      onFinish={({ rows = [] }: { rows?: TypeRow[] }) => onSave(Object.fromEntries(rows.map(row => [row.code.trim(), row.name.trim()])))}>
      <Form.List name="rows">
        {(fields, { add, remove }) => <>
          {fields.length === 0 && <Typography.Paragraph type="secondary">暂无配置，点击“新增一行”开始填写。</Typography.Paragraph>}
          {fields.map(field => <div key={field.key}><Space align="start" wrap>
            <Form.Item name={[field.name, 'code']} label={codeHint ? keyLabel + '（code）' : keyLabel} dependencies={['rows']} rules={[
              { required: true, whitespace: true, message: '请填写' + keyLabel },
              { max: 191, message: keyLabel + '最多 191 个字符' },
              ({ getFieldValue }) => ({ validator: async (_, value?: string) => {
                const rows: TypeRow[] = getFieldValue('rows') ?? [];
                if (value?.trim() && rows.filter(row => row?.code?.trim() === value.trim()).length > 1) throw new Error(keyLabel + '不能重复');
              } }),
            ]}><Input /></Form.Item>
            <Form.Item name={[field.name, 'name']} label="显示名称" rules={[
              { required: true, whitespace: true, message: '请填写显示名称' },
              { max: 255, message: '显示名称最多 255 个字符' },
            ]}><Input /></Form.Item>
            <Button danger aria-label={`删除第 ${field.name + 1} 行`} onClick={() => remove(field.name)}>删除</Button>
          </Space></div>)}
          <Form.Item><Button type="dashed" onClick={() => add({ code: '', name: '' })}>新增一行</Button></Form.Item>
        </>}
      </Form.List>
      <Button type="primary" htmlType="submit" loading={saving}>{submitLabel}</Button>
    </Form>;
}

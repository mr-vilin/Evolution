import { Form, Input } from 'antd';

interface MaskedCredentials {
  secret_id_masked: string | null;
  secret_key_masked: string | null;
}

export function TencentCredentialFields({ current }: { current?: MaskedCredentials }) {
  return <>
    {(['secret_id', 'secret_key'] as const).map(name => {
      const other = name === 'secret_id' ? 'secret_key' : 'secret_id';
      const label = name === 'secret_id' ? 'Secret ID' : 'Secret Key';
      return <Form.Item key={name} name={name} label={label} dependencies={[other]}
        extra={current ? '当前值 ' + (current[name === 'secret_id' ? 'secret_id_masked' : 'secret_key_masked'] ?? '—') : undefined}
        rules={[({ getFieldValue }) => ({
          required: !current || Boolean(getFieldValue(other)),
          message: '请填写' + label,
        }), {pattern: /^(?!.*\*)[!-~]{9,256}$/, message: '请输入完整凭据'}]}>
        <Input.Password maxLength={256} autoComplete="new-password"
          placeholder={current ? '更换时填写，两项留空保留当前凭据' : undefined} />
      </Form.Item>;
    })}
  </>;
}

import { useEffect, useState, type ComponentProps, type ReactNode } from 'react';
import { useSearchParams } from '@umijs/max';
import { App, Button, Card, ConfigProvider, Form, InputNumber, Space, Switch, Tabs, TimePicker, theme } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { ChangeLabelSettings } from '../components/ChangeLabelSettings';
import { EmployeeTypeSettings } from '../components/EmployeeTypeSettings';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { EventConnectionStatus, formatTableTime } from '../components/SyncPresentation';
import { request } from '../services/http';
import { useResource } from '../services/useResource';
import './OrganizationConfigPage.css';

interface Schedule { enabled: boolean; local_time: string; timezone: string; updated_at: string | null }
interface MonitorConfig { normal_minutes: number; disconnect_minutes: number }
interface Connection { status: string; last_event_received_at?: string | null; elapsed_minutes?: number | null }
const schedulePath = '/admin/api/settings/reconcile-schedule';
const monitorPath = '/admin/api/settings/event-monitor';

function SettingRow({ label, children }: { label: string; children: ReactNode }) {
  return <div className="config-setting-row"><span className="config-label">{label}</span><div>{children}</div></div>;
}

function ConfigForm<Values extends object>({ initialValues, save, children }: {
  initialValues: Values;
  save: (values: Values) => Promise<void>;
  children: (editing: boolean) => ReactNode;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<Values>();
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  async function submit(values: Values) {
    setSaving(true);
    try {
      await save(values);
      setEditing(false);
      message.success('配置已保存');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败，请重试');
    } finally {
      setSaving(false);
    }
  }
  return <Form form={form} initialValues={initialValues} disabled={saving} onFinish={submit}>
    {children(editing)}
    <Space size={8} className="config-actions">
      {editing ? <>
        <Button onClick={() => setEditing(false)}>取消</Button>
        <Button type="primary" htmlType="submit" loading={saving}>保存配置</Button>
      </> : <Button onClick={() => { form.resetFields(); setEditing(true); }}>编辑</Button>}
    </Space>
  </Form>;
}

function ReconcileSettings() {
  const schedule = useResource<Schedule>(schedulePath);
  const data = schedule.data;
  async function save(values: { enabled: boolean; local_time: Dayjs }) {
    await request(schedulePath, { method: 'PUT', body: { enabled: values.enabled, local_time: values.local_time.format('HH:mm'), timezone: 'Asia/Shanghai' } });
    schedule.reload();
  }
  return <ResourceState {...schedule}>{data && <ConfigForm save={save}
    initialValues={{ enabled: data.enabled, local_time: dayjs('2000-01-01T' + data.local_time) }}>
    {editing => <>
      <SettingRow label="启用每日核对">{editing
        ? <Form.Item name="enabled" valuePropName="checked"><Switch aria-label="启用每日核对" /></Form.Item>
        : data.enabled ? '已启用' : '已停用'}</SettingRow>
      <SettingRow label="执行时间（北京时间）">{editing
        ? <Form.Item name="local_time" rules={[{ required: true, message: '请选择执行时间' }]}><TimePicker aria-label="执行时间（北京时间）" format="HH:mm" minuteStep={5} /></Form.Item>
        : data.local_time}</SettingRow>
      <SettingRow label="时区">{data.timezone}</SettingRow>
      <SettingRow label="更新时间">{formatTableTime(data.updated_at)}</SettingRow>
    </>}
  </ConfigForm>}</ResourceState>;
}

function Minutes({ value, unit }: { value?: number | null; unit: '分钟前' | '分钟后' }) {
  return value == null ? <>-</> : <>{value} <span className="config-unit">{unit}</span></>;
}

function MinutesInput(props: ComponentProps<typeof InputNumber>) {
  return <div className="config-minutes-input">
    <InputNumber {...props} min={1} precision={0} />
    <span className="config-unit">分钟后</span>
  </div>;
}

function EventMonitorSettings() {
  const config = useResource<MonitorConfig>(monitorPath);
  const status = useResource<{ connection: Connection }>('/admin/api/status', true);
  const connection = status.data?.connection;
  useEffect(() => {
    const timer = window.setInterval(status.reload, 30000);
    return () => clearInterval(timer);
  }, [status.reload]);

  async function save(values: MonitorConfig) {
    await request(monitorPath, { method: 'PUT', body: values });
    config.reload();
    status.reload();
  }
  return <>
    <ResourceState {...status} loading={status.loading && !connection}>{connection && <>
      <SettingRow label="当前状态"><EventConnectionStatus status={connection.status} badge /></SettingRow>
      <SettingRow label="最近事件接收时间">{formatTableTime(connection.last_event_received_at)}</SettingRow>
      <SettingRow label="最近接收"><Minutes unit="分钟前" value={connection.last_event_received_at ? connection.elapsed_minutes : null} /></SettingRow>
    </>}</ResourceState>
    <ResourceState {...config}>{config.data && <ConfigForm initialValues={config.data} save={save}>
      {editing => (['normal_minutes', 'disconnect_minutes'] as const).map(field => {
        const disconnect = field === 'disconnect_minutes';
        const label = disconnect ? '断连异常' : '断连提醒';
        return <SettingRow key={field} label={label}>{editing
          ? <Form.Item name={field} dependencies={disconnect ? ['normal_minutes'] : undefined} rules={[
            { required: true, type: 'integer', min: 1, message: '请输入正整数' },
            ({ getFieldValue }) => ({ validator: (_, value) => !disconnect || value == null || value > getFieldValue('normal_minutes')
              ? Promise.resolve() : Promise.reject(new Error('断连异常时间必须大于断连提醒时间')) }),
          ]}><MinutesInput aria-label={label} /></Form.Item>
          : <Minutes unit="分钟后" value={config.data?.[field]} />}</SettingRow>;
      })}
    </ConfigForm>}</ResourceState>
  </>;
}

export default function OrganizationConfigPage() {
  const [params, setParams] = useSearchParams();
  const { token } = theme.useToken();
  const items = [
    { key: 'event-monitor', label: '飞书事件连接', children: <EventMonitorSettings /> },
    { key: 'schedule', label: '每日核对任务', children: <ReconcileSettings /> },
    { key: 'employee-types', label: '人员类型映射', children: <EmployeeTypeSettings /> },
    { key: 'change-labels', label: '变更字段映射', children: <ChangeLabelSettings /> },
  ];
  const activeKey = items.find(item => item.key === params.get('tab'))?.key ?? items[0].key;
  return <PageHeader className="config-center" area="组织管理" title="配置中心" description="管理飞书事件连接、每日核对任务及人员与变更字段映射。">
    <Card><ConfigProvider theme={{ components: { Tabs: { itemColor: token.colorTextSecondary } } }}>
      <Tabs activeKey={activeKey} onChange={value => setParams({ tab: value })} items={items} />
    </ConfigProvider></Card>
  </PageHeader>;
}

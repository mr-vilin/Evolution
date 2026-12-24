import { useEffect, useMemo, useState } from 'react';
import type { ReactNode } from 'react';
import { PageContainer } from '@ant-design/pro-components';
import { ArrowDownOutlined, ArrowUpOutlined, CopyOutlined, EyeOutlined, PlusOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons';
import { Alert, Badge, Button, Card, Checkbox, Empty, Form, Input, InputNumber, Modal, Radio, Space, Spin, Statistic, Table, Tabs, Tag, TimePicker, Typography } from 'antd';
import type { TableProps } from 'antd';
import type { Dayjs } from 'dayjs';
import dayjs from 'dayjs';
import { ApiError, query, request } from '../services/http';
import { useResource } from '../services/useResource';

const endpoint = '/admin/api/wechat/miniprograms';
type Orders = { shipping: { time: string; item_description: string } | null } | null;
type MiniProgram = { appid: string; name: string; orders: Orders };
type MiniProgramSettings = MiniProgram & {
  credential: { mode: 'url' | 'secret'; masked_url?: string | null; masked_bearer_token?: string | null };
  notifications: { time: string; quick: number | null; real_time: number | null };
};
type Metric = { value: string | number | null; error: string | null };
type Overview = { checked_at: string; connected: boolean; quick: Metric; real_time: Metric; pending: Metric | null };
type ShippingRun = {
  business_date: string;
  started_at: string;
  finished_at: string | null;
  status: 'running' | 'succeeded' | 'partial' | 'failed' | 'interrupted';
  processed: number;
  succeeded: number;
  failed: number;
  unconfirmed: number;
  failure_reason: string | null;
  retry_at: string | null;
  retry_kind: 'auto' | 'manual' | null;
  retry_count: number;
  retry_scope: 'pending' | 'recorded' | null;
  revision: number;
};
type Fields = {
  name: string;
  appid: string;
  mode: 'url' | 'secret';
  url?: string;
  bearer_token?: string;
  app_secret?: string;
  orders_enabled?: boolean;
  shipping_enabled?: boolean;
  time?: Dayjs;
  item_description?: string;
  quota_time: Dayjs;
  quick_enabled?: boolean;
  real_time_enabled?: boolean;
  quick?: number;
  real_time?: number;
};

const displayTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});
function formatTime(value: string | null) {
  if (!value) return '-';
  const parts = Object.fromEntries(displayTime.formatToParts(new Date(value)).map(part => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}
function maskAppId(appid: string) {
  return appid.length > 8 ? `${appid.slice(0, 4)}****${appid.slice(-4)}` : appid;
}
function copyAppId(appid: string) {
  if (typeof navigator !== 'undefined') void navigator.clipboard?.writeText(appid);
}
const renderTime = (value: string | null) => <Typography.Text type="secondary" style={{ fontSize: 12, lineHeight: '20px' }}>
  {formatTime(value)}
</Typography.Text>;
const required = { required: true, message: '请填写此项' };
const httpsUrl = {
  transform: (value: string) => value?.trim(), pattern: /^https:\/\/\S+$/i, message: '请输入完整的 HTTPS 地址',
};
const statusLabels = {
  running: ['processing', '执行中'],
  succeeded: ['success', '成功'],
  partial: ['warning', '有异常'],
  failed: ['error', '失败'],
  interrupted: ['default', '已中断'],
};

type WebhookFields = { url?: string; signature_enabled: boolean; signing_secret?: string };

function WebhookDialog({ close }: { close: () => void }) {
  const path = endpoint + '/notification-webhook';
  const status = useResource<{ configured: boolean; signature_enabled: boolean }>(path);
  const [form] = Form.useForm<WebhookFields>();
  const signing = Form.useWatch('signature_enabled', form);
  const newUrl = Form.useWatch('url', form)?.trim();
  const signed = Boolean(status.data?.signature_enabled);
  const [remove, setRemove] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function save(values: WebhookFields) {
    const url = values.url?.trim() || undefined;
    const secret = values.signature_enabled ? values.signing_secret || undefined : signed ? null : undefined;
    if (!remove && !url && secret === undefined) { close(); return; }
    setBusy(true);
    setError('');
    try {
      await request(path, { method: 'PUT', body: remove ? { url: null } : { url, signing_secret: secret } });
      close();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : '保存失败，请重试');
    } finally {
      setBusy(false);
    }
  }
  return <Modal open centered title="通知总配置" okText="保存" cancelText="取消" onCancel={close}
    confirmLoading={busy} okButtonProps={{ disabled: !status.data }} onOk={() => form.submit()}
    closable={!busy} mask={{ closable: !busy }} keyboard={!busy} cancelButtonProps={{ disabled: busy }}>
    {status.loading && <Spin aria-label="正在读取通知配置" />}
    {status.error && <Alert type="error" title={status.error.message} action={<Button onClick={status.reload}>重试</Button>} />}
    {status.data && <Form form={form} layout="vertical" disabled={busy} onFinish={save}
      initialValues={{ signature_enabled: signed }}>
      <Form.Item label="消息推送 Webhook 地址" name="url" rules={remove ? [] : status.data.configured ? [httpsUrl] : [required, httpsUrl]}
        extra="所有小程序共用此地址。支持飞书、企业微信和钉钉的文本机器人，以及兼容飞书文本格式的公网 HTTPS 接口。">
        <Input.Password autoComplete="new-password" maxLength={2048} visibilityToggle={false} disabled={remove || busy}
          placeholder={status.data.configured ? '已配置，填写新地址可更换' : 'https://'} />
      </Form.Item>
      <Form.Item name="signature_enabled" valuePropName="checked"
        extra="飞书和钉钉请填写机器人安全设置中的密钥。企业微信使用地址中的 key。">
        <Checkbox disabled={remove || busy}>签名校验</Checkbox>
      </Form.Item>
      {signing && !remove && <Form.Item name="signing_secret" label="签名密钥" preserve={false}
        rules={[
          { required: !signed || Boolean(newUrl), message: newUrl && signed ? '更换地址时请重新填写签名密钥' : '请填写签名密钥' },
          { pattern: /^\S+$/, message: '签名密钥不能包含空白字符' },
        ]}>
        <Input.Password autoComplete="new-password" maxLength={512} visibilityToggle={false}
          placeholder={signed && !newUrl ? '已配置，填写新值可更换' : '请输入机器人签名密钥'} />
      </Form.Item>}
      {status.data.configured && <Checkbox checked={remove} onChange={event => setRemove(event.target.checked)}>
        清除地址和密钥并停止全部推送
      </Checkbox>}
      {error && <Alert type="error" showIcon title={error} />}
    </Form>}
  </Modal>;
}

const defaultQuotaTime = '10:00';
const components = [
  { key: 'quick', label: '手机号快速验证组件' },
  { key: 'real_time', label: '手机号实时验证组件' },
] as const;

function QuotaRule({ component, label }: { component: 'quick' | 'real_time'; label: string }) {
  const enabledName = component + '_enabled';
  const enabled = Form.useWatch(enabledName);
  return <>
    <Form.Item name={enabledName} valuePropName="checked"><Checkbox>{label}余量提醒</Checkbox></Form.Item>
    {enabled && <Form.Item name={component} label={label + '提醒阈值（次）'}
      rules={[required, { type: 'integer', min: 1, max: 4294967295, message: '请输入 1 至 4294967295 之间的整数' }]}>
      <InputNumber min={1} max={4294967295} style={{ width: '100%' }} placeholder="余量低于此值时发送通知" />
    </Form.Item>}
  </>;
}

function SettingsDialog({ appid, close, saved }: {
  appid?: string;
  close: () => void;
  saved: () => void;
}) {
  const [form] = Form.useForm<Fields>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [activeTab, setActiveTab] = useState('basic');
  const [showBearerInput, setShowBearerInput] = useState(!appid);
  const [removeBearer, setRemoveBearer] = useState(false);
  const settingsPath = appid ? `${endpoint}/${appid}/settings` : null;
  const settings = useResource<MiniProgramSettings>(settingsPath);
  const app = settings.data;
  const currentCredential = app?.credential;
  const currentUrl = currentCredential?.masked_url;
  const currentBearer = currentCredential?.masked_bearer_token;
  const mode = Form.useWatch('mode', form) ?? currentCredential?.mode ?? 'url';
  const ordersEnabled = Form.useWatch('orders_enabled', form);
  const shippingEnabled = Form.useWatch('shipping_enabled', form);
  const shipping = app?.orders?.shipping;
  const quotaTime = app?.notifications?.time ?? defaultQuotaTime;

  async function save(values: Fields) {
    const orders: Orders = values.orders_enabled ? {
      shipping: values.shipping_enabled && values.time
        ? { time: values.time.format('HH:mm'), item_description: values.item_description!.trim() }
        : null,
    } : null;
    const name = values.name.trim();
    const changedRules: Partial<MiniProgramSettings['notifications']> = {};
    for (const { key } of components) {
      const threshold = values[`${key}_enabled`] ? values[key]! : null;
      if (threshold !== (app?.notifications?.[key] ?? null)) changedRules[key] = threshold;
    }
    const time = values.quota_time.format('HH:mm');
    if (time !== quotaTime) changedRules.time = time;
    const notifications = Object.keys(changedRules).length ? changedRules : undefined;
    const appSecret = values.app_secret?.trim();
    const url = values.url?.trim();
    const bearer = removeBearer ? null : values.bearer_token?.trim() || undefined;
    const credential = values.mode === 'secret'
      ? (appSecret ? { mode: 'secret', app_secret: appSecret } : undefined)
      : (url || bearer !== undefined ? { mode: 'url', url: url || undefined, bearer_token: bearer } : undefined);
    const ordersChanged = Boolean(orders) !== Boolean(app?.orders)
      || orders?.shipping?.time !== shipping?.time
      || orders?.shipping?.item_description !== shipping?.item_description;
    setBusy(true);
    setError('');
    try {
      await request(settingsPath ?? endpoint, {
        method: settingsPath ? 'PATCH' : 'POST',
        body: settingsPath
          ? { name: name === app?.name ? undefined : name, credential, orders: ordersChanged ? orders : undefined, notifications }
          : { appid: values.appid.trim(), name, credential, orders, notifications },
      });
      saved();
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : '保存失败，请重试');
    } finally {
      setBusy(false);
    }
  }

  const basicFields = <>
    <Form.Item label="小程序名称" name="name" rules={[{ ...required, whitespace: true }]}>
      <Input maxLength={120} />
    </Form.Item>
    {!appid && (
      <Form.Item label="AppID" name="appid" rules={[required, {
        transform: (value: string) => value?.trim(), pattern: /^wx[0-9a-f]{16}$/, message: '请输入有效的小程序 AppID',
      }]}>
        <Input maxLength={18} />
      </Form.Item>
    )}
    <Form.Item label="access_token 获取方式" name="mode" rules={[required]}>
      <Radio.Group options={[{ value: 'url', label: 'URL 地址' }, { value: 'secret', label: 'AppSecret' }]} />
    </Form.Item>
    {mode === 'secret' ? (
      <Form.Item label="AppSecret" name="app_secret" preserve={false}
        rules={currentCredential?.mode === 'secret' ? [] : [{ ...required, whitespace: true }]}>
        <Input.Password autoComplete="new-password" maxLength={256} visibilityToggle={false}
          placeholder={currentCredential?.mode === 'secret' ? '已配置，填写新值可更换' : undefined} />
      </Form.Item>
    ) : <>
      <Form.Item label="取令牌地址" name="url" preserve={false}
        rules={currentUrl ? [httpsUrl] : [required, httpsUrl]}>
        <Input className={currentUrl ? 'wechat-settings-masked-input' : undefined}
          placeholder={currentUrl ?? 'https://'} maxLength={2048} />
      </Form.Item>
      {(currentBearer || showBearerInput) ? <>
        <Form.Item label="Bearer Token（选填）" name="bearer_token" preserve={false}>
          <Input.Password className={currentBearer && !removeBearer ? 'wechat-settings-masked-input' : undefined}
            placeholder={removeBearer ? '保存后移除' : currentBearer ?? undefined}
            autoComplete="new-password" maxLength={2048} visibilityToggle={false} disabled={removeBearer || busy} />
        </Form.Item>
        {currentBearer && <Button type="link" size="small" className="wechat-settings-inline-action"
          onClick={() => {
            if (!removeBearer) form.setFieldValue('bearer_token', '');
            setRemoveBearer(!removeBearer);
          }}>{removeBearer ? '撤销移除' : '移除 Bearer Token'}</Button>}
      </> : <Button type="link" size="small" className="wechat-settings-inline-action"
        onClick={() => setShowBearerInput(true)}>配置 Bearer Token</Button>}
    </>}
  </>;
  const orderFields = <>
    <Form.Item name="orders_enabled" valuePropName="checked">
      <Checkbox>订单发货</Checkbox>
    </Form.Item>
    {ordersEnabled && <>
      <Form.Item name="shipping_enabled" valuePropName="checked">
        <Checkbox>自动上报发货</Checkbox>
      </Form.Item>
      {shippingEnabled && <>
        <Form.Item label="商品描述" name="item_description" rules={[{ ...required, whitespace: true }]}>
          <Input placeholder="例如，煲珠公物料" maxLength={120} />
        </Form.Item>
        <Form.Item label="每日执行时间（北京时间）" name="time" rules={[required]}>
          <TimePicker format="HH:mm" />
        </Form.Item>
        <Typography.Paragraph type="secondary">到点向微信上报所有待发货订单，采用统一发货、同城配送。配置 Webhook 后，每次任务结束自动推送当天的发货结果。</Typography.Paragraph>
      </>}
    </>}
  </>;
  const quotaFields = <>
    <Form.Item name="quota_time" label="每日通知时间（北京时间）" rules={[required]}>
      <TimePicker format="HH:mm" allowClear={false} needConfirm={false} />
    </Form.Item>
    <Typography.Paragraph type="secondary">配置 Webhook 后，每天按时检查余量，低于阈值的组件各提醒一次。</Typography.Paragraph>
    {components.map(({ key, label }) => <QuotaRule key={key} component={key} label={label} />)}
  </>;

  const formReady = !appid || Boolean(app);
  return <Modal open centered title={appid ? '设置' : '添加小程序'} okText={appid ? '保存' : '添加'} cancelText="取消"
    confirmLoading={busy} closable={!busy} mask={{ closable: !busy }} keyboard={!busy}
    classNames={{ container: 'wechat-settings-container', body: 'wechat-settings-body' }}
    okButtonProps={{ disabled: !formReady }} cancelButtonProps={{ disabled: busy }}
    onCancel={close} onOk={() => form.submit()}>
    {settings.loading && <Spin aria-label="正在读取小程序设置" />}
    {settings.error && <Alert type="error" showIcon title={settings.error.message}
      action={<Button size="small" onClick={settings.reload}>重试</Button>} />}
    {formReady && <Form form={form} layout="vertical" autoComplete="off" disabled={busy} onFinish={save}
      onFinishFailed={({ errorFields }) => {
        const field = errorFields[0]?.name;
        if (!field) return;
        const name = String(field[0]);
        if (['item_description', 'time'].includes(name)) setActiveTab('orders');
        else if (['quick', 'real_time', 'quota_time'].includes(name)) setActiveTab('quota');
        else setActiveTab('basic');
        requestAnimationFrame(() => form.scrollToField(field, { block: 'nearest', focus: true }));
      }}
      initialValues={{
        quota_time: dayjs(`2000-01-01T${quotaTime}:00`),
        name: app?.name, mode: currentCredential?.mode ?? 'url',
        orders_enabled: Boolean(app?.orders), shipping_enabled: Boolean(shipping),
        quick_enabled: app?.notifications?.quick != null, quick: app?.notifications?.quick ?? undefined,
        real_time_enabled: app?.notifications?.real_time != null, real_time: app?.notifications?.real_time ?? undefined,
        item_description: shipping?.item_description,
        time: shipping ? dayjs(`2000-01-01T${shipping.time}:00`) : undefined,
      }}>
      <Tabs activeKey={activeTab} onChange={setActiveTab} className="wechat-settings-tabs" items={[
        { key: 'basic', label: '基础设置', forceRender: true, children: basicFields },
        { key: 'orders', label: '订单设置', forceRender: true, children: orderFields },
        { key: 'quota', label: '余量通知', forceRender: true, children: quotaFields },
      ]} />
      {error && <Alert type="error" showIcon title={error} />}
    </Form>}
  </Modal>;
}

function MetricValue({ label, metric, suffix, disabled, action }: {
  label: string; metric?: Metric | null; suffix: string; disabled?: boolean; action?: ReactNode;
}) {
  return <div className="wechat-mini-program-metric">
    <div className="wechat-mini-program-metric-label">{label}</div>
    <div className="wechat-mini-program-metric-value">
      {disabled ? <Badge status="default" text="未开启" /> :
        <Statistic value={metric?.value ?? '-'} suffix={metric?.value == null ? undefined : suffix} />}
      {action}
    </div>
    {metric?.error && <Typography.Text type="warning">{metric.error}</Typography.Text>}
  </div>;
}

function ShippingHistoryDialog({ app, close, reload }: { app: MiniProgram; close: () => void; reload: number }) {
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<ShippingRun | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [sort, setSort] = useState<{ field: 'started_at' | 'finished_at'; order: 'ascend' | 'descend' } | null>(null);
  const prefix = endpoint + '/' + app.appid;
  const history = useResource<ShippingRun[]>(prefix + '/shipping-runs' + query({
    page, order_by: sort?.field ?? 'started_at', sort: sort?.order === 'ascend' ? 'asc' : 'desc', refresh: reload || undefined,
  }), true);
  const total = typeof history.meta.total === 'number' ? history.meta.total : 0;
  const pending = history.data?.some(row => row.status === 'running' || row.retry_at);
  const refresh = history.reload;
  useEffect(() => {
    if (!pending || history.loading || history.error) return;
    const timer = window.setTimeout(refresh, 5000);
    return () => window.clearTimeout(timer);
  }, [pending, history.loading, history.error, refresh]);
  async function retry() {
    if (!selected || submitting) return;
    setSubmitting(true);
    try {
      await request<ShippingRun>(prefix + '/shipping-runs/' + selected.business_date + '/retry', {
        method: 'POST', body: { revision: selected.revision },
      });
      setError('');
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : '提交结果未知，请刷新核对任务状态');
    } finally {
      setSubmitting(false);
      setSelected(null);
      refresh();
    }
  }
  const columns: TableProps<ShippingRun>['columns'] = [
    { title: '任务ID', dataIndex: 'business_date', width: 238, render: (date: string) => `${app.appid}/${date}` },
    { title: '状态', dataIndex: 'status', width: 104, render: (status: ShippingRun['status'], row) => {
      if (row.retry_at) return <Tag color="processing">{row.retry_kind === 'auto' ? '等待重试' : '已排队'}</Tag>;
      const [color, label] = statusLabels[status];
      return <Tag color={color}>{label}</Tag>;
    } },
    { title: '处理订单', dataIndex: 'processed', width: 84, align: 'right' as const },
    { title: '成功', dataIndex: 'succeeded', width: 60, align: 'right' as const },
    { title: '失败', dataIndex: 'failed', width: 60, align: 'right' as const },
    { title: '待核实', dataIndex: 'unconfirmed', width: 72, align: 'right' as const },
    { title: '失败原因', dataIndex: 'failure_reason', render: (value: string | null, row) => <>
      <div>{value?.trim() || '-'}</div>
      {row.retry_at && row.retry_kind === 'auto' && <Typography.Text type="secondary">
        第 {row.retry_count + 1}/3 次重试 · {formatTime(row.retry_at).slice(11)}
      </Typography.Text>}
      {!row.retry_at && row.status === 'failed' && row.retry_count === 3 &&
        <Typography.Text type="secondary">已自动重试 3 次</Typography.Text>}
    </> },
    ...(['started_at', 'finished_at'] as const).map((field) => ({
      title: field === 'started_at' ? '开始时间' : '结束时间', dataIndex: field, key: field,
      width: 146, render: renderTime, sorter: true, sortOrder: sort?.field === field ? sort.order : null,
      sortDirections: ['descend', 'ascend', 'descend'] as ('ascend' | 'descend')[],
    })),
    { title: '操作', key: 'action', fixed: 'end', width: 96, render: (_, row) => row.retry_scope
      ? <Button type="link" size="small" disabled={submitting || Boolean(history.error)}
          onClick={() => setSelected(row)}>重新执行</Button>
      : '-' },
  ];
  return <Modal open centered title={app.name + ' · 发货任务记录'} width={1312} footer={null} onCancel={close}>
    {error && <Alert type="error" showIcon title={error} style={{ marginBottom: 12 }} />}
    {history.error && <Alert type="warning" showIcon title={history.error.message} style={{ marginBottom: 12 }} />}
    <Table<ShippingRun> size="small" rowKey="business_date" dataSource={history.data ?? []}
      columns={columns} scroll={{ x: 1230, y: 'min(540px, max(120px, 100dvh - 260px))' }}
      loading={history.loading && !history.data} locale={{ emptyText: '暂无上报任务记录' }}
      pagination={{ current: page, pageSize: 10, total, showSizeChanger: false, hideOnSinglePage: true }}
      onChange={(pagination, _filters, sorter, extra) => {
        if (extra.action === 'paginate') setPage(pagination.current ?? 1);
        if (extra.action === 'sort' && !Array.isArray(sorter) && sorter.order
          && (sorter.field === 'started_at' || sorter.field === 'finished_at')) {
          setSort({ field: sorter.field, order: sorter.order });
          setPage(1);
        }
      }} />
    <Modal open={Boolean(selected)} centered title="确认重新执行发货任务？" okText="确认执行" cancelText="取消"
      confirmLoading={submitting} onOk={retry} onCancel={() => { if (!submitting) setSelected(null); }}>
      <p>{app.name} · {selected?.business_date}</p>
      <p>{selected?.retry_scope === 'pending'
        ? '将重新获取当前全部待发货订单，并向微信上报仍待发货的订单。'
        : '仅核对原任务的异常订单。仍待发货的失败订单将重新上报，待核实订单只查询状态。'}</p>
      {selected?.retry_at && <p>本次执行将替代已安排的下一次自动重试。</p>}
    </Modal>
  </Modal>;
}

function MiniProgramCard({ app, reload, openSettings, openHistory }: {
  app: MiniProgram; reload: number;
  openSettings: () => void; openHistory: () => void;
}) {
  const prefix = endpoint + '/' + app.appid;
  const overview = useResource<Overview>(prefix + '/overview' + query({ refresh: reload || undefined }));
  const { data } = overview;
  const connected = Boolean(data?.connected);
  const metric = (value: Metric | null | undefined) => overview.error || !data ? null : connected ? value : null;
  const connectionLabel = overview.error ? '连接失败' : connected ? '已连接' : data ? '连接失败' : '查询中';
  const connectionColor = overview.error || data ? (connected ? 'success' : 'error') : 'default';
  const shipping = app.orders?.shipping;
  const pendingLabel = shipping
    ? `待发货订单（${dayjs(`2000-01-01T${shipping.time}:00`).locale('en').format('h:mm A')}）`
    : '待发货订单';
  return <Card className="wechat-mini-program-card" size="small">
    <div className="wechat-mini-program-heading">
      <div className="wechat-mini-program-identity">
        <Typography.Text strong>{app.name}</Typography.Text>
        <Tag color={connectionColor}>{connectionLabel}</Tag>
        <div className="wechat-mini-program-appid">
          <Typography.Text type="secondary" title={app.appid}>{maskAppId(app.appid)}</Typography.Text>
          <Button className="wechat-mini-program-copy" type="text" size="small" title="复制 AppID" aria-label="复制 AppID"
            icon={<CopyOutlined aria-hidden />} onClick={() => copyAppId(app.appid)} />
        </div>
      </div>
      <Space size={8}>
        {overview.loading && <Spin size="small" aria-label="正在刷新" />}
        <Button type="link" size="small" icon={<SettingOutlined aria-hidden />} onClick={openSettings}>设置</Button>
      </Space>
    </div>
    <div className="wechat-mini-program-divider" />
    {overview.error && <Alert type="error" showIcon title={overview.error.message} style={{ marginBottom: 16 }} />}
    <div className="wechat-mini-program-metrics">
      <MetricValue label="手机号快速验证组件余量" metric={metric(data?.quick)} suffix="次" />
      <MetricValue label="手机号实时验证组件余量" metric={metric(data?.real_time)} suffix="次" />
      <MetricValue label={pendingLabel} metric={app.orders ? metric(data?.pending) : null} suffix="单" disabled={!app.orders}
        action={app.orders && <Button type="text" size="small" title="查看发货任务记录" aria-label="查看发货任务记录"
          icon={<EyeOutlined aria-hidden />} onClick={openHistory} />} />
    </div>
  </Card>;
}

const sortStorageKey = 'wechat-miniprogram-card-order';

function SortDialog({ apps, order, close, change }: {
  apps: MiniProgram[]; order: string[]; close: () => void; change: (next: string[]) => void;
}) {
  const [items, setItems] = useState(order);
  useEffect(() => setItems(order), [order]);
  function move(index: number, offset: number) {
    const target = index + offset;
    if (target < 0 || target >= items.length) return;
    const next = [...items];
    [next[index], next[target]] = [next[target], next[index]];
    setItems(next);
    change(next);
  }
  return <Modal open centered title="自定义小程序排序" okText="完成" cancelButtonProps={{ style: { display: 'none' } }} onOk={close} onCancel={close}>
    <Space orientation="vertical" size={8} style={{ display: 'flex' }}>
      {items.map((appid, index) => <div className="wechat-sort-row" key={appid}>
        <Typography.Text>{apps.find(app => app.appid === appid)?.name ?? appid}</Typography.Text>
        <Space size={0}><Button type="text" title="上移" aria-label="上移" icon={<ArrowUpOutlined />} disabled={index === 0} onClick={() => move(index, -1)} />
          <Button type="text" title="下移" aria-label="下移" icon={<ArrowDownOutlined />} disabled={index === items.length - 1} onClick={() => move(index, 1)} /></Space>
      </div>)}
    </Space>
  </Modal>;
}

export default function WechatMiniProgramsPage() {
  const [revision, setRevision] = useState(0);
  const [dialog, setDialog] = useState<'add' | 'settings' | 'history' | 'sort' | 'webhook' | null>(null);
  const [editingAppId, setEditingAppId] = useState<string>();
  const [historyApp, setHistoryApp] = useState<MiniProgram>();
  const [manualOrder, setManualOrder] = useState<string[]>(() => {
    try { return JSON.parse(localStorage.getItem(sortStorageKey) ?? '[]'); } catch { return []; }
  });
  const apps = useResource<MiniProgram[]>(endpoint, true);
  const appList = apps.data ?? [];
  const order = useMemo(() => {
    const known = new Set(appList.map(app => app.appid));
    const base = manualOrder.filter(appid => known.has(appid));
    return [...base, ...appList.map(app => app.appid).filter(appid => !base.includes(appid))];
  }, [appList, manualOrder]);
  const sortedApps = useMemo(() => order.map(appid => appList.find(app => app.appid === appid))
    .filter((app): app is MiniProgram => Boolean(app)), [appList, order]);
  function refresh() {
    apps.reload();
    setRevision(value => value + 1);
  }
  function saved() {
    setDialog(null);
    setEditingAppId(undefined);
    refresh();
  }
  function updateOrder(next: string[]) {
    setManualOrder(next);
    localStorage.setItem(sortStorageKey, JSON.stringify(next));
  }

  return <PageContainer title="组件用量" className="page-heading wechat-mini-programs-page">
    <Typography.Paragraph type="secondary" className="wechat-mini-programs-intro">查看已接入微信小程序的手机号组件余量、待发货订单及订单上报任务记录。</Typography.Paragraph>
    <Space wrap className="wechat-mini-programs-toolbar">
      <Button icon={<ReloadOutlined aria-hidden />} aria-label="刷新" onClick={refresh}>刷新</Button>
      <Button onClick={() => setDialog('sort')}>排序</Button>
      <Button icon={<SettingOutlined aria-hidden />} onClick={() => setDialog('webhook')}>通知总配置</Button>
      <Button type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => setDialog('add')}>新增小程序</Button>
    </Space>
    {apps.error && <Alert showIcon type="error" title={apps.error.message}
      action={<Button size="small" onClick={refresh}>重试</Button>} />}
    {!appList.length && apps.loading && <Spin />}
    {!appList.length && !apps.loading && !apps.error && <Card>
      <Empty description="还没有接入的小程序">
        <Button type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => setDialog('add')}>添加小程序</Button>
      </Empty>
    </Card>}
    {!!appList.length && <div className="wechat-mini-programs-cards">
      {sortedApps.map(app => <MiniProgramCard key={app.appid} app={app} reload={revision}
        openSettings={() => { setEditingAppId(app.appid); setDialog('settings'); }}
        openHistory={() => { setHistoryApp(app); setDialog('history'); }} />)}
    </div>}
    {dialog === 'sort' && <SortDialog apps={appList} order={order} close={() => setDialog(null)} change={updateOrder} />}
    {dialog === 'webhook' && <WebhookDialog close={() => setDialog(null)} />}
    {dialog === 'history' && historyApp && <ShippingHistoryDialog app={historyApp} reload={revision} close={() => { setDialog(null); setHistoryApp(undefined); }} />}
    {dialog === 'add' && <SettingsDialog close={() => setDialog(null)} saved={saved} />}
    {dialog === 'settings' && editingAppId && <SettingsDialog appid={editingAppId}
      close={() => { setDialog(null); setEditingAppId(undefined); }} saved={saved} />}
  </PageContainer>;
}

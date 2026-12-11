import { useState } from 'react';
import { PageContainer } from '@ant-design/pro-components';
import { PlusOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Checkbox, Col, Empty, Form, Input, Modal, Radio, Row, Space, Spin, Statistic, Table, Tag, TimePicker, Typography } from 'antd';
import type { TableProps } from 'antd';
import type { Dayjs } from 'dayjs';
import dayjs from 'dayjs';
import { ApiError, query, request } from '../services/http';
import { useResource } from '../services/useResource';

const endpoint = '/admin/api/wechat/miniprograms';
type Orders = { shipping: { time: string; item_description: string } | null } | null;
type MiniProgram = { appid: string; name: string; orders: Orders };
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
const renderTime = (value: string | null) => <Typography.Text type="secondary" style={{ fontSize: 12, lineHeight: '20px' }}>
  {formatTime(value)}
</Typography.Text>;
const required = { required: true, message: '请填写此项' };
const statusLabels = {
  running: ['processing', '执行中'],
  succeeded: ['success', '成功'],
  partial: ['warning', '有异常'],
  failed: ['error', '失败'],
  interrupted: ['default', '已中断'],
};

function SettingsDialog({ app, close, saved }: {
  app?: MiniProgram;
  close: () => void;
  saved: (result: MiniProgram) => void;
}) {
  const [form] = Form.useForm<Fields>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const mode = Form.useWatch('mode', form);
  const ordersEnabled = Form.useWatch('orders_enabled', form);
  const shippingEnabled = Form.useWatch('shipping_enabled', form);
  const shipping = app?.orders?.shipping;

  async function save(values: Fields) {
    const orders: Orders = values.orders_enabled ? {
      shipping: values.shipping_enabled && values.time
        ? { time: values.time.format('HH:mm'), item_description: values.item_description!.trim() }
        : null,
    } : null;
    const credential = values.mode === 'secret' ? { mode: 'secret', app_secret: values.app_secret?.trim() } : {
      mode: 'url', url: values.url?.trim(), bearer_token: values.bearer_token?.trim() || undefined,
    };
    setBusy(true);
    setError('');
    try {
      const { data } = await request<MiniProgram>(app ? `${endpoint}/${app.appid}/orders` : endpoint, {
        method: app ? 'PUT' : 'POST',
        body: app ? { orders } : { appid: values.appid.trim(), name: values.name.trim(), credential, orders },
      });
      saved(data);
    } catch (reason) {
      setError(reason instanceof ApiError ? reason.message : '保存失败，请重试');
    } finally {
      setBusy(false);
    }
  }

  return <Modal open title={app ? '订单设置' : '添加小程序'} okText={app ? '保存' : '添加'} cancelText="取消"
    confirmLoading={busy} closable={!busy} mask={{ closable: !busy }} keyboard={!busy}
    cancelButtonProps={{ disabled: busy }} onCancel={close} onOk={() => form.submit()}>
    <Form form={form} layout="vertical" autoComplete="off" disabled={busy} onFinish={save} initialValues={{
      mode: 'url', orders_enabled: Boolean(app?.orders), shipping_enabled: Boolean(shipping),
      item_description: shipping?.item_description,
      time: shipping ? dayjs(`2000-01-01T${shipping.time}:00`) : undefined,
    }}>
      {!app && <>
        <Form.Item label="小程序名称" name="name" rules={[{ ...required, whitespace: true }]}>
          <Input maxLength={120} />
        </Form.Item>
        <Form.Item label="AppID" name="appid" rules={[required, {
          transform: (value: string) => value?.trim(), pattern: /^wx[0-9a-f]{16}$/, message: '请输入有效的小程序 AppID',
        }]}>
          <Input maxLength={18} />
        </Form.Item>
        <Form.Item label="access_token 获取方式" name="mode" rules={[required]}>
          <Radio.Group options={[{ value: 'url', label: 'URL 地址' }, { value: 'secret', label: 'AppSecret' }]} />
        </Form.Item>
        {mode === 'secret' ? (
          <Form.Item label="AppSecret" name="app_secret" preserve={false} rules={[{ ...required, whitespace: true }]}>
            <Input.Password maxLength={256} />
          </Form.Item>
        ) : <>
          <Form.Item label="取令牌地址" name="url" preserve={false} rules={[required, {
            transform: (value: string) => value?.trim(), pattern: /^https:\/\/\S+$/i, message: '请输入完整的 HTTPS 地址',
          }]}>
            <Input placeholder="https://" maxLength={2048} />
          </Form.Item>
          <Form.Item label="Bearer Token（选填）" name="bearer_token" preserve={false}>
            <Input.Password maxLength={2048} />
          </Form.Item>
        </>}
      </>}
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
          <Typography.Text type="secondary">到点向微信上报所有待发货订单，采用统一发货、同城配送。</Typography.Text>
        </>}
      </>}
      {error && <Alert type="error" showIcon title={error} />}
    </Form>
  </Modal>;
}

function MetricValue({ label, metric, suffix }: { label: string; metric?: Metric | null; suffix: string }) {
  return <Space orientation="vertical" size={4}>
    <Statistic title={label} value={metric?.value ?? '-'} suffix={metric?.value == null ? undefined : suffix} />
    {metric?.error && <Typography.Text type="warning">{metric.error}</Typography.Text>}
  </Space>;
}

function ProgramDetails({ app, reload }: { app: MiniProgram; reload: number }) {
  const [page, setPage] = useState(1);
  const [sort, setSort] = useState<{ field: 'started_at' | 'finished_at'; order: 'ascend' | 'descend' }>({
    field: 'started_at', order: 'descend',
  });
  const prefix = `${endpoint}/${app.appid}`;
  const overview = useResource<Overview>(`${prefix}/overview${query({ refresh: reload || undefined })}`);
  const history = useResource<ShippingRun[]>(`${prefix}/shipping-runs${query({
    page, order_by: sort.field, sort: sort.order === 'ascend' ? 'asc' : 'desc', refresh: reload || undefined,
  })}`, true);
  const [confirmedTotal, setConfirmedTotal] = useState(0);
  if (typeof history.meta.total === 'number' && history.meta.total !== confirmedTotal) {
    setConfirmedTotal(history.meta.total);
  }
  const { data } = overview;
  const tokenError = data && !data.connected;
  const columns: TableProps<ShippingRun>['columns'] = [
    ...(['started_at', 'finished_at'] as const).map((field) => ({
      title: field === 'started_at' ? '开始时间' : '结束时间', dataIndex: field, key: field,
      width: 168, render: renderTime, sorter: true, sortOrder: sort.field === field ? sort.order : null,
      sortDirections: ['descend', 'ascend', 'descend'] as ('ascend' | 'descend')[],
    })),
    { title: '状态', dataIndex: 'status', width: 92, render: (status: ShippingRun['status']) => {
      const [color, label] = statusLabels[status];
      return <Tag color={color}>{label}</Tag>;
    } },
    { title: '处理订单', dataIndex: 'processed', align: 'right' as const },
    { title: '成功', dataIndex: 'succeeded', align: 'right' as const },
    { title: '失败', dataIndex: 'failed', align: 'right' as const },
    { title: '待核实', dataIndex: 'unconfirmed', align: 'right' as const },
  ];

  return <Space orientation="vertical" size={16} style={{ display: 'flex' }}>
    <Card size="small">
      <Space wrap size={12} style={{ marginBottom: 16 }}>
        <Typography.Text type="secondary">AppID ····{app.appid.slice(-4)}</Typography.Text>
        {data && <Tag color={data.connected ? 'success' : 'error'}>{data.connected ? '已连接' : '连接失败'}</Tag>}
        {data && <Typography.Text type="secondary">更新于 {formatTime(data.checked_at)}</Typography.Text>}
        {overview.loading && <Spin size="small" aria-label="正在刷新" />}
      </Space>
      {overview.error && <Alert type="error" showIcon title={overview.error.message} style={{ marginBottom: 12 }} />}
      {tokenError && <Alert type="warning" showIcon title={data.quick.error} style={{ marginBottom: 12 }} />}
      <Row gutter={[24, 16]}>
        <Col xs={24} sm={12} lg={app.orders ? 8 : 12}>
          <MetricValue label="手机号快速验证组件余量" metric={!tokenError ? data?.quick : null} suffix="次" />
        </Col>
        <Col xs={24} sm={12} lg={app.orders ? 8 : 12}>
          <MetricValue label="手机号实时验证组件余量" metric={!tokenError ? data?.real_time : null} suffix="次" />
        </Col>
        {app.orders && <Col xs={24} sm={12} lg={8}>
          <MetricValue label="待发货订单" metric={!tokenError ? data?.pending : null} suffix="单" />
          {app.orders.shipping && <Typography.Text type="secondary" style={{ display: 'block', marginTop: 4 }}>
            每日 {app.orders.shipping.time} 上报（北京时间）
          </Typography.Text>}
        </Col>}
      </Row>
    </Card>
    {history.error && <Alert type="warning" showIcon title={history.error.message} />}
    {confirmedTotal > 0 && (
      <Card title="发货任务执行记录" size="small">
        <Table<ShippingRun> size="small" rowKey="business_date" dataSource={history.data ?? []}
          columns={columns} scroll={{ x: 700 }} loading={history.loading}
          pagination={{ current: page, pageSize: 10, total: confirmedTotal, showSizeChanger: false, hideOnSinglePage: true }}
          onChange={(pagination, _filters, sorter, extra) => {
            if (extra.action === 'paginate') setPage(pagination.current ?? 1);
            if (extra.action === 'sort' && !Array.isArray(sorter) && sorter.order
              && (sorter.field === 'started_at' || sorter.field === 'finished_at')) {
              setSort({ field: sorter.field, order: sorter.order });
              setPage(1);
            }
          }} />
      </Card>
    )}
  </Space>;
}

export default function WechatMiniProgramsPage() {
  const [selected, setSelected] = useState('');
  const [revision, setRevision] = useState(0);
  const [dialog, setDialog] = useState<'add' | 'orders' | null>(null);
  const apps = useResource<MiniProgram[]>(endpoint, true);
  const current = apps.data?.find(app => app.appid === selected) ?? apps.data?.[0];

  function refresh() {
    apps.reload();
    setRevision(value => value + 1);
  }

  function saved(app: MiniProgram) {
    setSelected(app.appid);
    setDialog(null);
    refresh();
  }

  return <PageContainer title="微信小程序" className="page-heading" extra={current ? [
    <Button key="refresh" icon={<ReloadOutlined aria-hidden />} aria-label="刷新" onClick={refresh}>刷新</Button>,
    <Button key="add" type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => setDialog('add')}>新增小程序</Button>,
  ] : []}>
    {apps.error && <Alert showIcon type="error" title={apps.error.message}
      action={<Button size="small" onClick={refresh}>重试</Button>} />}
    {!current && apps.loading && <Spin />}
    {!current && !apps.loading && !apps.error && <Card>
      <Empty description="还没有接入的小程序">
        <Button type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => setDialog('add')}>添加小程序</Button>
      </Empty>
    </Card>}
    {current && <Space orientation="vertical" size={16} style={{ display: 'flex' }}>
      <Space wrap size={12} style={{ display: 'flex', justifyContent: 'space-between' }}>
        <Radio.Group aria-label="选择小程序" name="wechat-miniprogram" value={current.appid}
          onChange={event => setSelected(event.target.value)}
          options={apps.data?.map(app => ({ label: app.name, value: app.appid }))} />
        <Button type="text" icon={<SettingOutlined aria-hidden />} onClick={() => setDialog('orders')}>订单设置</Button>
      </Space>
      <ProgramDetails key={current.appid} app={current} reload={revision} />
    </Space>}
    {dialog && <SettingsDialog app={dialog === 'orders' ? current : undefined} close={() => setDialog(null)} saved={saved} />}
  </PageContainer>;
}

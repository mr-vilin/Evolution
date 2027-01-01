import { useEffect, useState } from 'react';
import { Button, DatePicker, Input, Select, Space, Tooltip, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import { DiffOutlined, EyeOutlined, FormOutlined, KeyOutlined, ReloadOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';
import { AdaptiveTableCard } from '../components/AdaptiveTableCard';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { TableActionButton } from '../components/TableActionButton';
import { formatTableTime } from '../components/SyncPresentation';
import { query } from '../services/http';
import { useResource } from '../services/useResource';
import { Inspection, labels, processing, Result, type RecordItem } from './svg/Inspection';
import { base, PromptEditor, Senders, type Sender } from './svg/Settings';
import './svg/styles.css';

const pageSize = 20;
const statusOptions = Object.entries(labels).map(([value, label]) => ({ value, label }));
function Thumbnail({ item, open }: { item: RecordItem; open: () => void }) {
  const [failed, setFailed] = useState(false);
  return <button type="button" className="svg-thumb" onClick={open} title={item.file_name}>
    {item.expired ? '文件已过期' : item.has_preview && !failed
      ? <img loading="lazy" src={base + '/' + item.inspection_id + '/files/preview'}
        alt="" onError={() => setFailed(true)} />
      : failed || item.status === 'error' ? '暂无预览' : '生成中…'}
    <span>{item.file_name}</span>
  </button>;
}

export default function SvgInspectionsPage() {
  const [compact, setCompact] = useState(() => window.innerWidth <= 640);
  useEffect(() => {
    const resize = () => setCompact(window.innerWidth <= 640);
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, []);
  const [day, setDay] = useState(() => formatTableTime(new Date().toISOString()).slice(0, 10));
  const [sender, setSender] = useState<number>();
  const [status, setStatus] = useState<string>();
  const [keyword, setKeyword] = useState('');
  const [search, setSearch] = useState('');
  const [order, setOrder] = useState({ sort: 'received_at', order: 'desc' });
  const [page, setPage] = useState(1);
  const [dialog, setDialog] = useState<'prompt' | 'senders'>();
  const [selected, select] = useState<string>();
  const senders = useResource<Sender[]>(base + '/senders', true);
  const records = useResource<RecordItem[]>(base + query({ day, sender_id: sender, status, keyword,
    ...order, page, page_size: pageSize }), true);
  const rows = records.data ?? [];
  const index = rows.findIndex(item => item.inspection_id === selected);
  const total = Number(records.meta.total ?? 0);

  useEffect(() => {
    if (!records.loading && !records.error && records.data && page > 1 && page > Math.ceil(total / pageSize)) {
      setPage(Math.max(1, Math.ceil(total / pageSize)));
    }
  }, [records.data, records.loading, records.error, page, total]);

  useEffect(() => {
    if (!records.loading && !records.error && records.data?.some(processing)) {
      const timer = setTimeout(records.reload, 5000);
      return () => clearTimeout(timer);
    }
  }, [records.data, records.loading, records.error, records.reload]);

  const times: TableColumnsType<RecordItem> = ['sent_at', 'received_at'].map(key => ({
    key, title: key === 'sent_at' ? '发送时间' : '接收时间', dataIndex: key, sorter: true, width: 176,
    sortOrder: order.sort !== key ? null : order.order === 'asc' ? 'ascend' : 'descend',
    render: value => <span className="svg-time">{formatTableTime(value)}</span>,
  }));
  function action(item: RecordItem) {
    const compare = item.has_reference && !item.expired;
    const label = item.expired ? '详情' : compare ? '对照' : '预览';
    return <TableActionButton tooltip={label} aria-label={label} icon={compare ? <DiffOutlined /> : <EyeOutlined />}
      onClick={() => select(item.inspection_id)} />;
  }
  const columns: TableColumnsType<RecordItem> = compact ? [{
    key: 'compact', title: '收件与检测结果', render: (_, item) =>
      <div className="svg-compact">
        <Thumbnail item={item} open={() => select(item.inspection_id)} />
        <div><strong>{item.sender}</strong> <Result status={item.status} />
          {item.reason && <Typography.Paragraph className="svg-reason" ellipsis={{ rows: 2 }}>{item.reason}</Typography.Paragraph>}
          <div className="svg-time">发送 {formatTableTime(item.sent_at)}</div>
          <div className="svg-time">接收 {formatTableTime(item.received_at)}</div>
          {action(item)}
        </div>
      </div>,
  }] : [
    { key: 'sender', title: '发送方', dataIndex: 'sender', fixed: 'left', width: 156, ellipsis: true },
    { key: 'file', title: 'SVG 内容', align: 'center', width: 180, render: (_, item) =>
      <Thumbnail item={item} open={() => select(item.inspection_id)} /> },
    { key: 'result', title: '检测结果', render: (_, item) => <>
      <Result status={item.status} />
      {item.reason && <Typography.Paragraph className="svg-reason" type="secondary"
        ellipsis={{ rows: 2, tooltip: item.reason }}>{item.reason}</Typography.Paragraph>}
    </> },
    ...times,
    { key: 'action', title: '操作', align: 'center', fixed: 'right', width: 96, render: (_, item) => action(item) },
  ];
  return <>
    <PageHeader title="SVG 检测" area="系统管理" extra={<Space wrap>
      <Button icon={<KeyOutlined />} onClick={() => setDialog('senders')}>发送方管理</Button>
      <Button type="primary" icon={<FormOutlined />} onClick={() => setDialog('prompt')}>检测提示词</Button>
    </Space>} />
    <AdaptiveTableCard<RecordItem> atPageEnd title="检测记录" rowKey="inspection_id"
      columns={columns} dataSource={rows} scroll={compact ? {} : { x: 990 }} showTable={!records.error && !!rows.length}
      headerExtra={<Typography.Text type="secondary">按接收日期归档 · 北京时间</Typography.Text>}
      onChange={(_, __, sorter, extra) => {
        if (extra.action !== 'sort' || Array.isArray(sorter)) return;
        setOrder({ sort: sorter.order ? String(sorter.columnKey) : 'received_at',
          order: sorter.order === 'ascend' ? 'asc' : 'desc' });
        setPage(1);
      }}
      pagination={{ current: page, pageSize, total, onChange: setPage, showSizeChanger: false, showTotal: n => '共 ' + n + ' 条' }}>
      <div className="svg-tools">
        <Space wrap>
          <DatePicker aria-label="接收日期" allowClear={false} value={dayjs(day)}
            onChange={value => { if (value) { setDay(value.format('YYYY-MM-DD')); setPage(1); } }} />
          <Select aria-label="发送方" value={sender} placeholder="全部发送方" allowClear style={{ width: 144 }}
            loading={senders.loading} options={senders.data?.map(s => ({ value: s.id, label: s.name }))}
            onChange={value => { setSender(value); setPage(1); }} />
          <Select aria-label="检测结果" value={status} placeholder="全部结果" allowClear style={{ width: 124 }}
            options={statusOptions} onChange={value => { setStatus(value); setPage(1); }} />
          {compact && <Select aria-label="排序" value={order.sort + ':' + order.order} style={{ width: 124 }}
            options={['received_at', 'sent_at'].flatMap(key => ['desc', 'asc'].map(direction => ({
              label: (key === 'sent_at' ? '发送' : '接收') + (direction === 'asc' ? '最早' : '最新'),
              value: key + ':' + direction,
            })))}
            onChange={value => { const [sort, direction] = value.split(':'); setOrder({ sort, order: direction }); setPage(1); }} />}
          <Tooltip title="刷新"><Button icon={<ReloadOutlined />} aria-label="刷新" loading={records.loading}
            onClick={() => { records.reload(); senders.reload(); }} /></Tooltip>
        </Space>
        <Input.Search placeholder="搜索文件名前缀" aria-label="搜索文件名前缀" maxLength={255} allowClear
          value={search} onChange={event => setSearch(event.target.value)} style={{ maxWidth: compact ? '100%' : 240 }}
          onSearch={value => { setKeyword(value.trim()); setPage(1); }} />
      </div>
      {senders.error && <ResourceState {...senders}>{null}</ResourceState>}
      <ResourceState {...records} loading={records.loading && !records.data} empty={!rows.length}>{null}</ResourceState>
    </AdaptiveTableCard>
    {dialog === 'prompt' && <PromptEditor close={() => setDialog(undefined)} saved={records.reload} />}
    {dialog === 'senders' && <Senders close={() => setDialog(undefined)} saved={senders.reload} />}
    {selected && <Inspection key={selected} id={selected} close={() => select(undefined)} reload={records.reload}
      previous={index > 0 ? () => select(rows[index - 1].inspection_id) : undefined}
      next={index >= 0 && index < rows.length - 1 ? () => select(rows[index + 1].inspection_id) : undefined} />}
  </>;
}

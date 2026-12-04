import { useEffect, useState } from 'react';
import { Button, Input, Modal, Space, Tabs, Tag } from 'antd';
import type { TableColumnsType } from 'antd';
import { HistoryOutlined, ReloadOutlined } from '@ant-design/icons';
import { AdaptiveTableCard } from '../components/AdaptiveTableCard';
import { TableActionButton } from '../components/TableActionButton';
import { formatTableTime } from '../components/SyncPresentation';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { query } from '../services/http';
import { useResource } from '../services/useResource';

interface Authorization {
  scope: string;
  appkey: string;
  vender_id: string;
  created_ms: number;
  expires_ms: number;
  masked_token: string;
}

interface PushRecord {
  id: string;
  appkey: string | null;
  vender_id: string | null;
  created_ms: number | null;
  expires_ms: number | null;
  result: string;
  reason: string | null;
  position: number | null;
  request_id: string;
}

function cellText(value: string | null | undefined) {
  return value?.trim() || '-';
}

function timeText(value: number | null) {
  const date = typeof value === 'number' ? new Date(value) : null;
  const iso = date && Number.isFinite(date.valueOf()) ? date.toISOString() : null;
  return <span style={{fontSize:12, lineHeight:'20px', fontWeight:400, color:'var(--app-muted)'}}>
    {formatTableTime(iso)}
  </span>;
}

function TokenDialog({row, close}: {row: Authorization; close: () => void}) {
  const token = useResource<{token: string}>(`/admin/api/jd/authorizations/${encodeURIComponent(row.scope)}/token`);
  return <Modal open centered title="查看 token" onCancel={close} footer={<Button onClick={close}>关闭</Button>}>
    <ResourceState {...token}>
      <div style={{overflowWrap:'anywhere', userSelect:'all'}}>{token.data?.token}</div>
    </ResourceState>
  </Modal>;
}

const outcomes: Record<string, string> = {
  created: '首次接收', updated: '已更新', duplicate: '重复推送', stale: '旧推送晚到',
  conflict: '创建时间冲突', failed: '接收失败',
};

function Toolbar({reload, onSearch, clear, search}: {search: string; reload: () => void; onSearch: (term: string) => void; clear?: () => void}) {
  return <div style={{display:'flex', flexWrap:'wrap', gap:8, justifyContent:'space-between', marginBottom:16}}>
    <Space>{clear && <Button onClick={clear}>查看全部</Button>}<Button icon={<ReloadOutlined />} onClick={reload}>刷新</Button></Space>
    <Input.Search aria-label="搜索应用或商家" defaultValue={search} placeholder="搜索应用ID或商家编号" allowClear maxLength={191}
      onSearch={onSearch} style={{width:260,maxWidth:'100%'}} />
  </div>;
}

function History({ selected, clear }: { selected: Authorization | null; clear: () => void }) {
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const records = useResource<PushRecord[]>('/admin/api/jd/history' + query({page, search, scope: selected?.scope}));
  const columns: TableColumnsType<PushRecord> = [
    { key: 'app', title: '应用ID', dataIndex: 'appkey', fixed: 'left', width: 180, render: cellText },
    { key: 'merchant', title: '商家编号', dataIndex: 'vender_id', width: 150, render: cellText },
    { key: 'result', title: '处理结果', dataIndex: 'result', width: 140, render: value => cellText(value) === '-' ? '-' : <Tag color={({failed:'error', conflict:'warning', created:'success', updated:'success'} as Record<string,string>)[value]}>{outcomes[value] ?? value}</Tag> },
    { key: 'reason', title: '失败原因', width: 210, render: (_, row) => row.reason?.trim() ? [row.position && `第 ${row.position} 条`, row.reason].filter(Boolean).join(' · ') : '-' },
    { key: 'created', title: '创建时间', dataIndex: 'created_ms', width: 190, render: timeText },
    { key: 'expires', title: '到期时间', dataIndex: 'expires_ms', width: 190, render: timeText },
  ];
  return <AdaptiveTableCard<PushRecord> atPageEnd title={selected ? `${selected.appkey} / ${selected.vender_id} 的推送历史` : '全部推送历史'}
    rowKey="id" dataSource={records.data ?? []} columns={columns} scroll={{x:1060}}

    pagination={{current:page,pageSize:20,total:Number(records.meta.total ?? 0),onChange:setPage,showSizeChanger:false}}
    showTable={!records.loading && !records.error && !!records.data?.length}>
    <Toolbar search={search} reload={records.reload} clear={selected ? clear : undefined} onSearch={term => {setSearch(term); setPage(1);}} />
    <ResourceState {...records} empty={!records.data?.length}>{null}</ResourceState>
  </AdaptiveTableCard>;
}

export default function JdAuthorizationsPage() {
  const [revealed, setRevealed] = useState<Authorization | null>(null);
  const [tab, setTab] = useState('current');
  const [page, setPage] = useState(1);
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<Authorization | null>(null);
  const current = useResource<Authorization[]>(tab === 'current' ? '/admin/api/jd/authorizations' + query({page, search}) : null);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const observed = Date.now();
    const next = Math.min(...(current.data ?? []).map(row => row.expires_ms).filter(value => value > now));
    if (!Number.isFinite(next)) return;
    const timer = window.setTimeout(() => setNow(Date.now()), Math.max(0, Math.min(next - observed, 2_147_483_647)));
    return () => window.clearTimeout(timer);
  }, [current.data, now]);
  const columns: TableColumnsType<Authorization> = [
    { key:'app', title:'应用ID', dataIndex:'appkey', fixed:'left', width:180, render:cellText },
    { key:'merchant', title:'商家编号', dataIndex:'vender_id', width:150, render:cellText },
    { key:'token', title:'token', dataIndex:'masked_token', width:115, render:(value, row) =>
      value?.trim() ? <Button type="link" aria-label="查看 token" onClick={() => setRevealed(row)}>{value}</Button> : '-' },
    { key:'status', title:'状态', width:95, render:(_, row) => row.expires_ms == null ? '-' : row.expires_ms <= now ? <Tag>已过期</Tag> : <Tag color="success">有效</Tag> },
    { key:'created', title:'创建时间', dataIndex:'created_ms', width:190, render:timeText },
    { key:'expires', title:'到期时间', dataIndex:'expires_ms', width:190, render:timeText },
    { key:'action', title:'操作', fixed:'right', width:100, render:(_, row) => <TableActionButton tooltip="推送历史" aria-label="查看推送历史" icon={<HistoryOutlined />} onClick={() => {setSelected(row); setTab('history');}} /> },
  ];
  return <PageHeader title="京东授权">
    {revealed && <TokenDialog row={revealed} close={() => setRevealed(null)} />}
    <Tabs activeKey={tab} onChange={key => {setSelected(null); setTab(key);}}
      items={[{key:'current',label:'当前授权'},{key:'history',label:'推送历史'}]} />
    {tab === 'history' ? <History key={selected?.scope ?? 'all'} selected={selected} clear={() => setSelected(null)} />
      : <AdaptiveTableCard<Authorization> atPageEnd title="当前授权" rowKey="scope" columns={columns}
          dataSource={current.data ?? []} scroll={{x:1020}}

          pagination={{current:page,pageSize:20,total:Number(current.meta.total ?? 0),onChange:setPage,showSizeChanger:false}}
          showTable={!current.loading && !current.error && !!current.data?.length}>
          <Toolbar search={search} reload={current.reload} onSearch={term => {setSearch(term); setPage(1);}} />
          <ResourceState {...current} empty={!current.data?.length}>{null}</ResourceState>
        </AdaptiveTableCard>}
  </PageHeader>;
}

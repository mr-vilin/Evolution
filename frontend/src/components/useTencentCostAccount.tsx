import { useState } from 'react';
import { SwapOutlined } from '@ant-design/icons';
import { Modal, Pagination, Radio, Space } from 'antd';
import { TableActionButton } from './TableActionButton';
import { useResource } from '../services/useResource';
import type { TencentAccount } from '../pages/TencentAccountsPage';

const storageKey = 'evolution.tencent-cost-account';
const pageSize = 5;
let firstVisitInDocument = true;

function readSelection() {
  try {
    if (firstVisitInDocument) {
      firstVisitInDocument = false;
      // A new document navigation includes OAuth login and newly opened tabs.
      const navigation = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined;
      if (navigation?.type === 'navigate') sessionStorage.removeItem(storageKey);
    }
    return sessionStorage.getItem(storageKey);
  } catch {
    return null;
  }
}

export function tencentCostAccountLabel(account: TencentAccount) {
  return `${account.alias}（${account.uin}）${account.is_enabled ? '' : ' · 已停用'}`;
}

export function useTencentCostAccount() {
  const accounts = useResource<TencentAccount[]>('/admin/api/tencent/accounts');
  const [selected, setSelected] = useState(readSelection);
  const [draft, setDraft] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const rows = accounts.data ?? [];
  const account = rows.find(row => row.id === selected) ?? rows[0];
  const currentPage = Math.min(page, Math.max(1, Math.ceil(rows.length / pageSize)));
  const subTitle = account && <span className="tencent-cost-account-heading">
    <span className="tencent-cost-account-name" title={tencentCostAccountLabel(account)}>账号：{tencentCostAccountLabel(account)}</span>
    <TableActionButton tooltip="切换账号" aria-label="切换账号" icon={<SwapOutlined />} size="small" onClick={() => {
      setDraft(account.id);
      setPage(Math.floor(rows.findIndex(row => row.id === account.id) / pageSize) + 1);
    }} />
  </span>;
  const modal = <Modal centered title="切换腾讯云账号" open={draft !== null} okText="确定" cancelText="取消"
    onCancel={() => setDraft(null)} okButtonProps={{disabled: !rows.some(row => row.id === draft)}}
    onOk={() => {
      if (draft === null) return;
      setSelected(draft);
      setDraft(null);
      try { sessionStorage.setItem(storageKey, draft); } catch { /* Page selection remains available. */ }
    }}>
    <Radio.Group aria-label="腾讯云账号" value={draft} onChange={event => setDraft(event.target.value)} style={{width:'100%'}}>
      <Space orientation="vertical" size={16} style={{width:'100%'}}>
        {rows.slice((currentPage - 1) * pageSize, currentPage * pageSize).map(row =>
          <Radio key={row.id} value={row.id}>{tencentCostAccountLabel(row)}</Radio>)}
      </Space>
    </Radio.Group>
    {rows.length > pageSize && <Pagination current={currentPage} pageSize={pageSize} total={rows.length}
      showSizeChanger={false} onChange={setPage} align="end" style={{marginTop:24}} />}
  </Modal>;
  return {accounts, account, subTitle, modal};
}

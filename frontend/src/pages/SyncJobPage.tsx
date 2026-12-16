import { Link, useParams } from '@umijs/max';
import { useEffect, useState, type Key } from 'react';
import { Alert, App, Badge, Button, Card, Descriptions, Input, Modal, Select, Space, Tag, Tooltip } from 'antd';
import type { SyncJob, SyncJobDetail } from '../domain';
import { query, request } from '../services/http';
import { useResource } from '../services/useResource';
import { PageHeader } from '../components/PageHeader';
import { ResourceState } from '../components/ResourceState';
import { AdaptiveTableCard } from '../components/AdaptiveTableCard';
import { CopyValue } from '../components/CopyValue';
import { EmployeeIdentity } from '../components/EmployeeIdentity';
import { FileTextOutlined, InfoCircleOutlined, ReloadOutlined } from '@ant-design/icons';
import { ChangeDetails, type OrganizationChange } from '../components/ChangeDetails';
import { RawChangeDiff, type RawRecord } from '../components/RawChangeDiff';
import { TableActionButton } from '../components/TableActionButton';
import { formatTableTime, label, SyncProgress, SyncStatus, syncPhases, syncTypes } from '../components/SyncPresentation';

const PAGE_SIZE = 20;
const changeTypes = { unchanged: '无变化', create: '新增', update: '更新', delete: '删除' };
const changeColors = { unchanged: 'default', create: 'success', update: 'processing', delete: 'error' };
const changeOptions = [
  { value: 'unchanged', label: '无变化' }, { value: 'changed', label: '有变化' },
  { value: 'create', label: '新增' }, { value: 'update', label: '更新' }, { value: 'delete', label: '删除' },
];

function SyncRecordDetails({ objectType, recordId }: { objectType: string; recordId: number }) {
  const resource = useResource<OrganizationChange[]>('/admin/api/organization-changes' + query({
    object_type: objectType, record_id: recordId,
  }));
  const record = resource.data?.[0];
  return <ResourceState {...resource} empty={resource.data !== null && !record}>
    {record && <ChangeDetails record={record} />}
  </ResourceState>;
}

function SyncRawResult({ jobPath, row }: { jobPath: string; row: SyncJobDetail }) {
  const resource = useResource<RawRecord[]>(jobPath + '/results/raw' + query({
    object_type: row.object_type, object_id: row.object_id,
  }));
  return <ResourceState {...resource} loading={resource.loading || (!resource.data && !resource.error)}>
    {resource.data && <RawChangeDiff records={resource.data} />}
  </ResourceState>;
}

function SyncJobWarning({ job }: { job: SyncJob }) {
  const reason = job.error_detail || job.error_code;
  if (job.status === 'failed') {
    return <Alert className="block-gap" showIcon type="warning" title="任务未全部完成，已入库的批次保留" description={reason} />;
  }
  if (job.status === 'queued' && reason) {
    return <Alert className="block-gap" showIcon type="warning" title="等待自动重试" description={reason} />;
  }
  if ((job.failure_count ?? 0) > 0) {
    return <Alert className="block-gap" showIcon type="warning" title="存在异常对象，请检查处理结果"
      description={`有 ${job.failure_count} 个对象待核验`} />;
  }
  return null;
}

export function SyncJobPage() {
  const { id } = useParams<{ id: string }>();
  return <SyncJobDetailPage key={id} id={id} />;
}

function SyncJobDetailPage({ id }: { id?: string }) {
  const { message } = App.useApp();
  const jobPath = id ? `/admin/api/sync/jobs/${encodeURIComponent(id)}` : null;
  const detail = useResource<SyncJob>(jobPath && jobPath + '/progress', true);
  const [objectType, setObjectType] = useState<'employee' | 'department'>('employee');
  const [busy, setBusy] = useState(false);
  const [resultStatus, setResultStatus] = useState<string>();
  const [changeFilter, setChangeFilter] = useState<string | undefined>('changed');
  const [keyword, setKeyword] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [expanded, setExpanded] = useState<readonly Key[]>([]);
  function changePage(next: number) {
    setPage(next);
    setExpanded([]);
  }
  const [rawRow, setRawRow] = useState<SyncJobDetail | null>(null);
  const resultPath = jobPath && jobPath + '/results' + query({
    object_type: objectType, change_type: changeFilter, status: resultStatus, keyword: search, page, page_size: PAGE_SIZE,
  });
  const results = useResource<SyncJobDetail[]>(resultPath, true);
  const job = detail.data;
  const resultCounts = results.meta.object_counts as Record<'employee' | 'department', number> | undefined;
  const [lastCounts, setLastCounts] = useState(resultCounts);
  const counts = resultCounts ?? lastCounts;
  const actualPage = typeof results.meta.page === 'number' ? results.meta.page : page;
  const total = typeof results.meta.total === 'number' ? results.meta.total : 0;

  useEffect(() => {
    if (resultCounts) setLastCounts(resultCounts);
  }, [resultCounts]);

  useEffect(() => {
    if (results.meta.requested_page === page && actualPage !== page) {
      setPage(actualPage);
      setExpanded([]);
    }
  }, [actualPage, page, results.meta.requested_page]);

  useEffect(() => {
    if (keyword.trim() === search) return;
    const timer = window.setTimeout(() => {
      setSearch(keyword.trim());
      setPage(1);
      setExpanded([]);
    }, 250);
    return () => clearTimeout(timer);
  }, [keyword, search]);

  useEffect(() => {
    if (detail.loading || !job || !['queued', 'running'].includes(job.status)) return;
    const timer = window.setTimeout(detail.reload, 3000);
    return () => clearTimeout(timer);
  }, [detail.loading, detail.reload, job]);

  const displayedAttempt = results.meta.attempt;
  const displayedRevision = results.meta.result_revision;
  const displayedStatus = results.meta.status;
  useEffect(() => {
    if (!job || results.loading || results.error || typeof displayedAttempt !== 'number'
      || typeof displayedRevision !== 'number' || job.attempt === undefined || job.result_revision === undefined) return;
    if (displayedAttempt > job.attempt || displayedRevision > job.result_revision) {
      if (!detail.loading && !detail.error) detail.reload();
      return;
    }
    const queuedOrRunning = displayedStatus === 'queued' || displayedStatus === 'running';
    if (job.attempt > displayedAttempt || job.result_revision > displayedRevision
      || (job.attempt === displayedAttempt && queuedOrRunning && ['succeeded', 'failed', 'cancelled'].includes(job.status))) {
      if (job.attempt > displayedAttempt) setExpanded([]);
      results.reload();
    }
  }, [job, detail.loading, detail.error, detail.reload, results.loading, results.error, results.reload,
    displayedAttempt, displayedRevision, displayedStatus]);
  async function retry() {
    if (!jobPath) return;
    setBusy(true);
    try {
      await request(jobPath + '/retry', { method: 'POST' });
      message.success('重试任务已提交');
      detail.reload();
    }
    catch (error) { message.error(error instanceof Error ? error.message : '重试失败'); }
    finally { setBusy(false); }
  }
  return <PageHeader className="sync-page sync-job-detail" area="组织管理" title="同步任务详情" extra={<Space>
    <Link to="/sync">返回组织同步</Link>
    {job?.status === 'failed' && job.type !== 'initialize' && <Button danger loading={busy} onClick={retry}>重试任务</Button>}
  </Space>}>
    <ResourceState {...detail} loading={!job && (detail.loading || !detail.error)}>{job && <>
      <Card title="基本信息"><Descriptions column={{ xs: 1, sm: 1, md: 3 }} items={[
        { key: 'type', label: '任务类型', children: <Space size={4}>
          {label(syncTypes, job.type)}
          <CopyValue label="任务 ID" value={job.job_id ?? job.id ?? id} />
        </Space> },
        { key: 'scope', label: '任务范围', children: job.root_department_name ? `${job.root_department_name}及后代` : job.root_department_id ?? '全企业' },
        { key: 'trigger', label: '触发机制', children: job.trigger_label ?? '—' },
        { key: 'executor', label: '执行人', children: job.executor_name && job.executor_name !== '系统'
          ? <EmployeeIdentity name={job.executor_name} avatar={job.executor_avatar_url} /> : job.executor_name || '-' },
        { key: 'phase', label: '执行阶段', children: label(syncPhases, job.phase) },
        { key: 'attempts', label: '执行次数', children: job.execution_count ?? '—' },
        { key: 'progress', label: '进度', children: <SyncProgress job={job} /> },
        { key: 'status', label: '任务状态', span: 'filled', children: <SyncStatus value={job.status === 'succeeded' && job.failure_count ? 'completed_with_errors' : job.status} /> },
        { key: 'start', label: '开始时间', children: formatTableTime(job.started_at) },
        { key: 'end', label: '结束时间', children: formatTableTime(job.finished_at) },
      ]} /></Card>
      <SyncJobWarning job={job} />
    </>}</ResourceState>
      <div className="sync-section sync-results">
        <AdaptiveTableCard<SyncJobDetail> atPageEnd narrowLeftWidth={280} title="同步结果" rowKey={row => String(row.id ?? row.object_type + ':' + row.object_id)}
          dataSource={results.data ?? []} showTable={!results.error}
          loading={results.loading || (!results.data && !results.error)}
          pagination={{ current: actualPage, pageSize: PAGE_SIZE, total, onChange: changePage, showSizeChanger: false }}
          expandable={{
            rowExpandable: row => Boolean(row.record_ids?.length),
            expandedRowKeys: expanded,
            onExpandedRowsChange: setExpanded,
            expandedRowRender: (row, _index, _indent, isExpanded) => isExpanded && row.record_ids?.map(recordId =>
              <div key={recordId}>
                {row.record_ids!.length > 1 && <span className="sync-caption">#{recordId}</span>}
                <SyncRecordDetails objectType={row.object_type} recordId={recordId} />
              </div>),
          }}
          scroll={{ x: 960 }} columns={[
            { key: 'name', title: '对象名称', fixed: 'left', width: 280, render: (_, row) => <div className="event-object-cell">
              {row.object_type === 'employee' ? <EmployeeIdentity name={row.object_name || row.object_id} avatar={row.avatar_url} /> : <Tooltip title={row.object_name || row.object_id} trigger={['hover', 'focus']}>
                <span className="event-object-name" tabIndex={0}>{row.object_name || row.object_id}</span></Tooltip>}
              <CopyValue label="对象 ID" value={row.object_id} /></div> },
            { key: 'change', title: '变更类型', width: 110, render: (_, row) => row.change_type
              ? <Tag variant="filled" color={changeColors[row.change_type]}>{changeTypes[row.change_type]}</Tag> : '-' },
            { key: 'status', title: '处理结果', width: 120, render: (_, row) => {
              if (row.status === 'succeeded') return <Tag color="success">成功</Tag>;
              if (row.status !== 'failed') return <Tag>待处理</Tag>;
              return <Space size={4}><Tag color="error">失败</Tag>
                <Tooltip title={[row.error_message, row.error_code].filter(Boolean).join(' · ') || '未记录错误信息'} trigger={['hover', 'focus']}>
                  <InfoCircleOutlined tabIndex={0} aria-label="查看错误信息" />
                </Tooltip></Space>;
            } },
            { key: 'records', title: '变更记录', render: (_, row) => row.record_ids?.length
              ? <Space size={8} wrap>{row.record_ids.map(recordId => <Link key={recordId}
                to={'/logs' + query({ object_type: row.object_type, record_id: recordId })}>#{recordId}</Link>)}</Space> : '-' },
            { key: 'time', title: '执行时间', width: 180, render: (_, row) =>
              <span className="sync-caption">{row.finished_at ? formatTableTime(row.finished_at) : '—'}</span> },
            { key: 'raw', title: '操作', fixed: 'right', width: 96, render: (_, row) => row.has_raw_changes
              ? <TableActionButton size="small" tooltip="查看原始记录" aria-label="查看原始记录"
                icon={<FileTextOutlined />} onClick={() => setRawRow(row)} />
              : <Tooltip title="暂无原始变更记录"><span tabIndex={0}><Button type="text" size="small" disabled
                aria-label="查看原始记录" icon={<FileTextOutlined />} /></span></Tooltip> },
          ]}>
          <div className="sync-toolbar">
            <Space size={8} wrap><Select aria-label="对象类型" style={{ width: 168 }} value={objectType} onChange={value => { setObjectType(value); changePage(1); }} options={[
              { value: 'employee', label: <Space size={4}><span>成员</span>
                <Badge color="var(--color-text-disabled)" count={counts?.employee} showZero overflowCount={Number.MAX_SAFE_INTEGER} />
              </Space> },
              { value: 'department', label: <Space size={4}><span>部门</span>
                <Badge color="var(--color-text-disabled)" count={counts?.department} showZero overflowCount={Number.MAX_SAFE_INTEGER} />
              </Space> },
            ]} />
            <Select aria-label="变更类型" allowClear placeholder="全部变更类型" value={changeFilter} style={{ width: 140 }}
              onChange={value => { setChangeFilter(value); changePage(1); }} options={changeOptions} />
            <Select aria-label="处理结果" allowClear placeholder="全部处理结果" value={resultStatus} style={{ width: 140 }}
              onChange={value => { setResultStatus(value); changePage(1); }} options={[
                { value: 'succeeded', label: '成功' }, { value: 'failed', label: '失败' }, { value: 'pending', label: '待处理' },
              ]} />
            <Tooltip title="刷新"><Button icon={<ReloadOutlined />} aria-label="刷新处理结果" onClick={() => {
              detail.reload();
              results.reload();
            }} /></Tooltip></Space>
            <Input.Search allowClear value={keyword} onChange={event => setKeyword(event.target.value)}
              onSearch={value => { setSearch(value.trim()); changePage(1); }} placeholder="搜索名称或对象 ID" style={{ maxWidth: 260 }} />
          </div>
          {results.error && <ResourceState {...results}>{null}</ResourceState>}
        </AdaptiveTableCard>
      </div>
      <Modal title="原始记录 JSON" width={1100} open={Boolean(rawRow)} onCancel={() => setRawRow(null)} footer={null}>
        {jobPath && rawRow && <SyncRawResult key={rawRow.id} jobPath={jobPath} row={rawRow} />}
      </Modal>
  </PageHeader>;
}
export default SyncJobPage;

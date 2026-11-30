from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from app.persistence.models import EventInbox, DatasetState, SystemSetting
from app.feishu.event_history import evidence

EVENT_TYPES = tuple(f'contact.{kind}.{action}_v3' for kind in ('user', 'department') for action in ('created', 'updated', 'deleted')) + ('contact.scope.updated_v3',)


def normalize_event(payload, app_id, tenant_key):
    header = payload.get('header') or {}
    if not app_id or not tenant_key or header.get('app_id') != app_id or header.get('tenant_key') != tenant_key:
        raise ValueError('EVENT_IDENTITY_MISMATCH')
    if not header.get('event_id') or header.get('event_type') not in EVENT_TYPES:
        raise ValueError('EVENT_HEADER_INVALID')
    kind = 'user_id' if '.user.' in header['event_type'] else 'open_department_id'
    obj = (payload.get('event') or {}).get('object') or {}
    identifier = obj.get(kind)
    if header['event_type'] == 'contact.scope.updated_v3': identifier = 'scope'
    stored = evidence(header, payload.get('event') or {})
    if not identifier:
        stored['error_code'] = 'EVENT_OBJECT_ID_MISSING'
    return {'event_id': header['event_id'], 'event_type': header['event_type'], 'object_id': identifier, 'payload': stored, 'status': 'queued' if identifier else 'failed'}


def receive(sessions, payload, app_id, tenant_key):
    # 先读已提交的状态，初始化发布持锁期间到达的事件也要立即跳过。
    with sessions() as db:
        epoch = db.scalar(select(DatasetState.dataset_epoch).where(
            DatasetState.id == 1, DatasetState.initialization_status == 'complete',
        ))
    if epoch is None:
        return None
    row = normalize_event(payload, app_id, tenant_key)
    try:
        with sessions.begin() as db:
            # 与发布和重置共用状态行锁，防止收件跨越重新初始化。
            state = db.get(DatasetState, 1, with_for_update=True)
            if state is None or state.initialization_status != 'complete' or state.dataset_epoch != epoch:
                return None
            now = datetime.now(timezone.utc)
            row['payload']['received_precise'] = now.isoformat(timespec='microseconds')
            db.add(EventInbox(**row, attempts=0, received_at=now.replace(tzinfo=None)))
            db.flush()
            if row['event_type'] == 'contact.scope.updated_v3':
                state.coverage_status = 'unknown'
                db.merge(SystemSetting(setting_key='coverage_invalidated',value='true'))
            if row['object_id']:
                db.scalar(select(SystemSetting).where(SystemSetting.setting_key == 'task_queue_lock').with_for_update())
                previous = db.get(SystemSetting, 'feishu_last_event_received_at')
                if previous is None or datetime.fromisoformat(previous.value) < now:
                    db.merge(SystemSetting(setting_key='feishu_last_event_received_at', value=now.isoformat()))
    except IntegrityError:
        with sessions() as db:
            if db.get(EventInbox, row['event_id']) is None:
                raise
    return row

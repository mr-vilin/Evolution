"""组织变更字段的显示名称，只在读取历史时应用。"""
import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy import select

from app.dependencies import get_admin_identity, get_runtime, require_admin_write
from app.persistence.models import ChangeLog, SystemSetting

ObjectType = Literal['employee', 'department']
router = APIRouter(prefix='/settings/change-field-labels')


def setting_key(object_type):
    return f'change_field_labels.{object_type}'


def field_labels(db, object_type):
    row = db.get(SystemSetting, setting_key(object_type))
    return json.loads(row.value) if row else {}


class FieldLabels(BaseModel):
    labels: dict[str, str]
    previous: dict[str, str]
    field_order: list[str] | None = None
    previous_order: list[str] | None = None

    @field_validator('labels')
    @classmethod
    def normalize(cls, labels):
        result = {}
        for field, name in labels.items():
            field, name = field.strip(), name.strip()
            if not field or not name or field in result or len(field) > 191 or len(name) > 255:
                raise ValueError('字段键和显示名称须有效，组内字段键不能重复')
            result[field] = name
        if len(json.dumps(result, ensure_ascii=False).encode()) > 65535:
            raise ValueError('本组配置超过可保存大小')
        return result


@router.get('/{object_type}')
def get_labels(object_type: ObjectType, identity=Depends(get_admin_identity), runtime=Depends(get_runtime)):
    with runtime.sessions() as db:
        labels = field_labels(db, object_type)
        return {'data': labels, 'meta': {'field_order': list(labels)}}


@router.put('/{object_type}')
def save_labels(object_type: ObjectType, body: FieldLabels, authorization=Depends(require_admin_write),
                runtime=Depends(get_runtime)):
    key = setting_key(object_type)
    identity, _ = authorization
    with runtime.sessions.begin() as db:
        db.scalar(select(SystemSetting).where(SystemSetting.setting_key == 'task_queue_lock').with_for_update())
        before = field_labels(db, object_type)
        if body.field_order is None and body.previous_order is None:
            # 旧客户端只修改名称，保留已有项顺序，新字段追加到末尾。
            order = [k for k in before if k in body.labels] + [k for k in body.labels if k not in before]
        else:
            for keys, labels in ((body.field_order, body.labels), (body.previous_order, body.previous)):
                if keys is None or len(keys) != len(labels) or set(keys) != set(labels):
                    raise HTTPException(422, {'code': 'INVALID_FIELD_ORDER', 'message': '排序必须完整包含本组字段且不能重复'})
            order = body.field_order
        after = {field: body.labels[field] for field in order}
        changed = list(before.items()) != list(after.items())
        stale = before != body.previous or (body.previous_order is not None and list(before) != body.previous_order)
        if changed and stale:
            raise HTTPException(409, {'code': 'CHANGE_LABELS_CONFLICT', 'message': '此组配置已被其他管理员修改，请刷新页面后重新核对'})
        if changed:
            db.merge(SystemSetting(setting_key=key, value=json.dumps(after, ensure_ascii=False)))
            db.add(ChangeLog(object_type='settings', object_id=key, source='admin', actor=f'admin:{identity.open_id}',
                             before_data={'labels': before, 'field_order': list(before)},
                             after_data={'labels': after, 'field_order': order}, committed_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    return {'data': after, 'meta': {'field_order': order}}

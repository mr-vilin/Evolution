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
        return {'data': field_labels(db, object_type), 'meta': {}}


@router.put('/{object_type}')
def save_labels(object_type: ObjectType, body: FieldLabels, authorization=Depends(require_admin_write),
                runtime=Depends(get_runtime)):
    key = setting_key(object_type)
    identity, _ = authorization
    with runtime.sessions.begin() as db:
        db.scalar(select(SystemSetting).where(SystemSetting.setting_key == 'task_queue_lock').with_for_update())
        before = field_labels(db, object_type)
        if before != body.previous and before != body.labels:
            raise HTTPException(409, {'code': 'CHANGE_LABELS_CONFLICT', 'message': '此组配置已被其他管理员修改，请刷新页面后重新核对'})
        if before != body.labels:
            db.merge(SystemSetting(setting_key=key, value=json.dumps(body.labels, ensure_ascii=False)))
            db.add(ChangeLog(object_type='settings', object_id=key, source='admin', actor=f'admin:{identity.open_id}',
                             before_data=before, after_data=body.labels, committed_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    return {'data': body.labels, 'meta': {}}

"""采集完整候选；普通同步可在采集中提交独立批次，分页异常仍向上抛出。"""
from dataclasses import dataclass, field
import logging
import re
from enum import Enum
from datetime import datetime,timezone
from urllib.parse import urlsplit

from app.feishu.initialization_requests import FeishuRequestFailure
from app.feishu.sync_diagnostics import UserDetailFailure


GENERIC_VALIDATION_MESSAGE = '必填字段或关系未通过校验'
EMPLOYEE_ERRORS = {
    'FEISHU_UNAVAILABLE': '读取飞书员工详情时请求异常，未取得有效响应',
    'FEISHU_API_ERROR': '飞书接口拒绝请求，请检查应用配置和通讯录范围',
    'FEISHU_PERMISSION_REQUIRED': '缺少飞书接口权限，请检查通讯录授权',
    'FEISHU_TOKEN_MISSING': '未能获取飞书访问令牌',
    'FEISHU_DETAIL_MISSING': '飞书响应缺少员工详情',
    'FEISHU_ID_MISMATCH': '飞书返回的员工标识与请求不一致',
    'FEISHU_NAME_UNREADABLE': '员工姓名缺失或格式异常',
    'FEISHU_STATUS_UNREADABLE': '无法确认员工的离职或退出状态',
    'FEISHU_MEMBERSHIP_UNREADABLE': '无法读取员工的部门归属',
    'DEPARTMENT_RELATION_UNREADABLE': '员工关联的部门尚未核实',
    'PRIMARY_DEPARTMENT_INVALID': '主部门缺失、不唯一或不在员工所属部门中',
    'MOBILE_EMPTY': '员工手机号为空',
    'MOBILE_INVALID': '员工手机号格式异常',
}


def object_error_message(kind, reason, message=None):
    if message and message != GENERIC_VALIDATION_MESSAGE:
        return message
    if kind == 'employee' and reason:
        return '，'.join(EMPLOYEE_ERRORS.get(code, GENERIC_VALIDATION_MESSAGE) for code in reason.split(','))
    return GENERIC_VALIDATION_MESSAGE


@dataclass
class Candidate:
    departments: dict = field(default_factory=dict)
    employees: dict = field(default_factory=dict)
    pending: list = field(default_factory=list)
    coverage_status: str = "unknown"
    full: bool = False
    collection_started_at: str | None = None
    initialization_proof: dict | None = None
    pending_reasons: dict = field(default_factory=dict)
    detail_keys: dict | None = None
    unavailable_mobiles: dict[str, str] = field(default_factory=dict)
    unavailable_emails: dict[str, str] = field(default_factory=dict)
    unavailable_seats: dict[str, str] = field(default_factory=dict)
    pending_messages: dict[tuple[str, str], str] = field(default_factory=dict)


def _custom_value(raw, field_id, allow_text=False):
    """读取飞书 custom_attrs 的单选值，保留未知选项而不静默清空。"""
    if not field_id:
        return None, None, False
    values = raw.get('custom_attrs') or raw.get('custom_fields') or []
    if isinstance(values, dict):
        values = [{'id': key, 'value': value} for key, value in values.items()]
    for item in values if isinstance(values, list) else []:
        if not isinstance(item, dict) or str(item.get('id') or item.get('field_id')) != str(field_id):
            continue
        value = item.get('value')
        if allow_text and item.get('type') == 'TEXT':
            if not isinstance(value, dict) or 'text' not in value:
                raise RuntimeError('FEISHU_CUSTOM_TEXT_UNREADABLE')
            text = value['text']
            if text is not None and (not isinstance(text, str) or len(text) > 255):
                raise RuntimeError('FEISHU_CUSTOM_TEXT_VALUE_UNSUPPORTED')
            return None, text, True
        if isinstance(value, dict):
            return value.get('id') or value.get('option_id'), value.get('option_value') or value.get('name') or value.get('text'), True
        if isinstance(value, list):
            if len(value) > 1:
                raise RuntimeError('FEISHU_CUSTOM_ENUM_VALUE_UNSUPPORTED')
            value = value[0] if value else None
        if isinstance(value, dict):
            return value.get('id') or value.get('option_id'), value.get('name') or value.get('text'), True
        return (str(value) if value not in (None, '') else None), None, True
    return None, None, False


ACCOUNT_FLAGS = ('is_frozen', 'is_resigned', 'is_activated', 'is_exited', 'is_unjoin')


def _employee_type(raw, mappings, known_options):
    """飞书 employee_type 是数字 code；保留旧适配格式并使用配置中的显示名。"""
    value = raw.get('employee_type')
    if isinstance(value, dict):
        identifier, name = value.get('id'), value.get('name')
    elif 'employee_type' in raw:
        identifier, name = value, None
    else:
        identifier, name = raw.get('employee_type_id'), raw.get('employee_type_name')
    if identifier is not None and type(identifier) not in (str, int):
        raise RuntimeError('FEISHU_EMPLOYEE_TYPE_UNREADABLE')
    identifier = str(identifier) if identifier not in (None, '') else None
    if identifier is not None and (not identifier.strip() or len(identifier) > 191):
        raise RuntimeError('FEISHU_EMPLOYEE_TYPE_UNREADABLE')
    if name is not None and (not isinstance(name, str) or len(name) > 255):
        raise RuntimeError('FEISHU_EMPLOYEE_TYPE_UNREADABLE')
    options = mappings.get('employee_type_options')
    if options is not None:
        return identifier, options.get(identifier), bool(identifier and identifier not in options)
    return identifier, name if identifier else None, bool(identifier and known_options is not None and identifier not in known_options)


class MobileState(Enum):
    READABLE = ('readable', '可读', None)
    HIDDEN = ('unreadable', '不可见', None)
    OMITTED = ('not_collected', '未返回', None)
    EMPTY = ('readable', '手机号为空', 'MOBILE_EMPTY')
    INVALID = ('unreadable', '手机号格式异常', 'MOBILE_INVALID')

    def __init__(self, readability, message, issue):
        self.readability = readability
        self.message = message
        self.issue = issue

    @classmethod
    def from_detail(cls, raw):
        if raw.get('mobile_visible') is False:
            return cls.HIDDEN
        if 'mobile' not in raw:
            return cls.OMITTED
        value = raw['mobile']
        if value is None or isinstance(value, str) and not value.strip():
            return cls.EMPTY
        if (isinstance(value, str) and len(value) <= 128 and re.fullmatch(r'\+?[\d ()-]+', value.strip())
                and any(char.isdigit() for char in value)):
            return cls.READABLE
        return cls.INVALID


def enterprise_email_fact(raw):
    if 'enterprise_email' not in raw:
        return None, 'not_collected'
    email = raw['enterprise_email']
    if isinstance(email, str):
        email = email.strip() or None
    if email is None:
        return None, 'readable'
    if not isinstance(email, str) or len(email) > 254:
        return None, 'unreadable'
    local, _, domain = email.partition('@')
    if not all(re.fullmatch(r"[\w!#$%&'*+/=?^`{|}~-]+", part) for part in local.split('.')):
        return None, 'unreadable'
    if '.' not in domain:
        return None, 'unreadable'
    for part in domain.split('.'):
        if len(part) > 63 or part.startswith('-') or part.endswith('-') or not part.replace('-', '').isalnum():
            return None, 'unreadable'
    return email, 'readable'


def seat_names_fact(raw):
    """只同步人员详情中的席位名称，顺序变化不产生虚假变更。"""
    if 'assign_info' not in raw:
        return None, 'not_collected'
    assignments = raw['assign_info']
    if not isinstance(assignments, list):
        return None, 'unreadable'
    names = set()
    for item in assignments:
        if not isinstance(item, dict):
            continue
        localized = item.get('i18n_name')
        chinese = localized.get('zh_cn') if isinstance(localized, dict) else None
        for name in (chinese, item.get('product_name')):
            if isinstance(name, str) and name.strip():
                names.add(name.strip())
                break
    if assignments and not names:
        return None, 'unreadable'
    return sorted(names), 'readable'


def optional_user_facts(raw, mobile_state=None):
    """保留原始字段的缺省、可读空值和不可读，不从 SDK 类型推定权限。"""
    status = raw.get('status') if isinstance(raw.get('status'), dict) else {}
    facts, readability = {}, {}
    for key in ACCOUNT_FLAGS:
        value = status.get(key)
        facts[key] = value if type(value) is bool else None
        readability[key] = 'not_collected' if key not in status else 'readable' if type(value) is bool else 'unreadable'
    mobile_state = mobile_state or MobileState.from_detail(raw)
    readability['mobile'] = mobile_state.readability
    facts['mobile'] = raw['mobile'].strip() if mobile_state is MobileState.READABLE else None
    # 用来源字段名记录可读性，旧批次只有 email，不能视为已采集企业邮箱。
    facts['email'], readability['enterprise_email'] = enterprise_email_fact(raw)
    facts['seat_names'], readability['seat_names'] = seat_names_fact(raw)
    avatar = raw.get('avatar')
    avatar_url = None
    if isinstance(avatar, dict):
        for size in ('avatar_240', 'avatar_72', 'avatar_640', 'avatar_origin'):
            value = avatar.get(size)
            if isinstance(value, str) and 0 < len(value) <= 2048:
                try:
                    url = urlsplit(value)
                    if url.scheme == 'https' and url.hostname and not url.username and not url.password:
                        avatar_url = value
                        break
                except ValueError:
                    pass
    empty_avatar = avatar is None or (isinstance(avatar, dict) and all(value in (None, '') for value in avatar.values()))
    readability['avatar_url'] = 'not_collected' if 'avatar' not in raw else 'readable' if avatar_url or empty_avatar else 'unreadable'
    facts['avatar_url'] = avatar_url
    joined = raw.get('join_time')
    # 保留飞书原始 Unix 秒（包括 0），拒绝布尔、毫秒及超出日期范围的值。
    valid_joined = type(joined) is int and 0 <= joined <= 253402271999
    readability['join_time'] = 'not_collected' if 'join_time' not in raw else 'readable' if joined is None or valid_joined else 'unreadable'
    facts['join_time'] = joined if valid_joined else None
    facts['field_readability'] = readability
    return facts


def department_relation_exempt(status):
    return (status.get('is_resigned') is True or status.get('is_exited') is True
            or status.get('is_unjoin') is True or status.get('is_activated') is False)


def normalize_user(raw, custom_mappings=None, employee_type_options=None):
    status=raw.get('status')
    if not isinstance(status,dict) or not any(type(status.get(key)) is bool for key in ('is_resigned','is_exited')):
        raise RuntimeError('FEISHU_STATUS_UNREADABLE')
    inactive=status.get('is_resigned') is True or status.get('is_exited') is True
    relations_readable=isinstance(raw.get('department_ids'),list) and all(isinstance(d,str) and d for d in raw['department_ids'])
    if not relations_readable and not department_relation_exempt(status):
        raise RuntimeError('FEISHU_MEMBERSHIP_UNREADABLE')
    identifier = raw["user_id"]
    if not isinstance(identifier,str) or not identifier: raise RuntimeError('FEISHU_ID_MISMATCH')
    if not isinstance(raw.get('name'), str) or not raw['name'].strip() or len(raw['name']) > 255:
        raise RuntimeError('FEISHU_NAME_UNREADABLE')
    departments = list(dict.fromkeys(raw['department_ids'])) if relations_readable else None
    primaries = {order["department_id"] for order in (raw.get("orders") or []) if isinstance(order,dict) and order.get("is_primary_dept") is True and order.get("department_id")} if relations_readable else set()
    primary = next(iter(primaries)) if len(primaries) == 1 else None
    inconsistent = bool(departments and len(primaries) != 1) or (primary is not None and primary not in departments)
    mappings = custom_mappings or {}
    optional_field_issues = []
    try:
        type_id, type_name, _ = _employee_type(raw, mappings, employee_type_options)
    except RuntimeError:
        type_id, type_name = None, None
        optional_field_issues.extend(['employee_type_id', 'employee_type_name'])
    try:
        role_id, role_name, _ = _custom_value(raw, mappings.get('permission_role'))
    except RuntimeError:
        role_id, role_name = None, None
        optional_field_issues.extend(['permission_role_id', 'permission_role_name'])
    try:
        store_id, store_name, _ = _custom_value(raw, mappings.get('store_attribute'), allow_text=True)
    except RuntimeError:
        store_id, store_name = None, None
        optional_field_issues.extend(['store_attribute_id', 'store_attribute_name'])
    if optional_field_issues:
        logging.getLogger(__name__).warning('organization.optional_fields_invalid fields=%s', ','.join(optional_field_issues))
    quality_issues = []
    mobile_state = MobileState.from_detail(raw)
    facts = optional_user_facts(raw, mobile_state)
    if mobile_state.issue:
        quality_issues.append(mobile_state.issue)
    if inconsistent:
        quality_issues.append('PRIMARY_DEPARTMENT_INVALID')
    quality = 'pending_verification' if quality_issues else 'complete'
    return {**facts, "id": identifier, "feishu_user_id": identifier, "open_id": raw.get("open_id"), "name": raw["name"], "employee_no": raw.get("employee_no"), "employee_type_id": type_id, "employee_type_name": type_name, "job_title": raw.get('job_title'), "leader_user_id": raw.get('leader_user_id'), "permission_role_id": role_id, "permission_role_name": role_name, "store_attribute_id": store_id, "store_attribute_name": store_name, "status": "inactive" if inactive else "active", "primary_department_id": primary if not inconsistent else None, "sync_quality": quality, "department_ids": departments, "quality_issues": quality_issues, "optional_field_issues": optional_field_issues}


def normalize_department(raw):
    if not isinstance(raw.get('status'),dict) or type(raw['status'].get('is_deleted')) is not bool:
        raise RuntimeError('FEISHU_STATUS_UNREADABLE')
    identifier = raw["open_department_id"]
    if not isinstance(identifier,str) or not identifier: raise RuntimeError('FEISHU_ID_MISMATCH')
    if not isinstance(raw.get('name'), str) or not raw['name'].strip() or len(raw['name']) > 255:
        raise RuntimeError('FEISHU_NAME_UNREADABLE')
    parent_readable=isinstance(raw.get('parent_department_id'),str) and bool(raw['parent_department_id'])
    inactive=raw['status']['is_deleted']
    if not parent_readable and not inactive: raise RuntimeError('FEISHU_PARENT_UNREADABLE')
    value={"id": identifier, "feishu_department_id": identifier, "parent_id": raw['parent_department_id'] if parent_readable else None, "name": raw["name"], "leader_user_id": raw.get('leader_user_id'), "status": "inactive" if inactive else "active", "sync_quality": "complete" if parent_readable else 'pending_verification', "is_root": False}
    if 'leader_user_id' not in raw:
        value.pop('leader_user_id')
    if isinstance(raw.get('chat_id'), str):
        value['chat_id'] = raw['chat_id']
    if isinstance(raw.get('leaders'), list):
        leaders = {}
        for item in raw['leaders']:
            if not isinstance(item, dict):
                break
            user_id = item.get('leaderID') or item.get('leader_id')
            role = item.get('leaderType', item.get('leader_type'))
            if not isinstance(user_id, str) or not user_id or type(role) is not int or role not in (1, 2):
                break
            leaders[user_id] = {'user_id': user_id, 'leader_type': role}
        else:
            value['leaders'] = sorted(leaders.values(), key=lambda leader: (leader['leader_type'], leader['user_id']))
    if not parent_readable:value['parent_unreadable']=True
    return value


class Collector:
    def __init__(self, api, coverage_verified=False, progress=None, custom_mappings=None, employee_type_options=None):
        self.api, self.coverage_verified = api, coverage_verified
        self.custom_mappings = custom_mappings or {}
        self.employee_type_options = employee_type_options
        self.progress=progress
        self.on_batch = None
        self.discovered_employees = None

    def _progress(self,phase,result):
        if self.on_batch:
            self.on_batch(result)
        if self.progress:
            departments = len(set(result.departments) | {key for kind, key in result.pending if kind == 'department'})
            employees = len(set(result.employees) | {key for kind, key in result.pending if kind == 'employee'})
            known = phase in ('employees', 'collected')
            self.progress(phase=phase,departments_processed=departments,employees_processed=employees,
                departments_total=departments if known else None,
                employees_total=employees if phase == 'collected' else self.discovered_employees if known else None)

    def _department(self,identifier,detail_keys=None):
        raw=self.api.detail('department',identifier)
        if raw.get('open_department_id')!=identifier:raise RuntimeError('FEISHU_ID_MISMATCH')
        if detail_keys is not None:
            detail_keys[('department', identifier)] = set(raw)
        return normalize_department(raw)

    def collect(self, root=None, previous_departments=(), previous_users=()):
        self.discovered_employees = None
        result = Candidate(full=root is None,collection_started_at=datetime.now(timezone.utc).isoformat())
        result.departments["0"] = {"id": "0", "feishu_department_id": "0", "parent_id": None, "name": "组织", "status": "active", "sync_quality": "complete", "is_root": True}
        users, roots, groups = set(), [], []
        self._progress('scopes',result)
        for page in self.api.pages("scopes"):
            roots.extend(page.get("department_ids", []))
            users.update(page.get("user_ids", []))
            groups.extend(page.get("group_ids", []))
        if root: users.clear()
        users.update(previous_users)
        queue = [root] if root else list(dict.fromkeys(["0", *roots]))
        visited = set()
        while queue:
            identifier = queue.pop()
            if identifier in visited:
                continue
            visited.add(identifier)
            if identifier != "0":
                result.departments[identifier] = self._department(identifier)
                if result.departments[identifier]['status']=='inactive':
                    self._progress('departments',result)
                    continue
            for page in self.api.pages("children", department_id=identifier):
                queue.extend(item["open_department_id"] for item in page.get("items", []))
            for page in self.api.pages("users", department_id=identifier):
                users.update(item["user_id"] for item in page.get("items", []))
            self._progress('departments',result)
        for identifier in set(previous_departments)-set(result.departments)-{'0'}:
            try:
                result.departments[identifier]=self._department(identifier)
            except RuntimeError:
                result.pending.append(('department',identifier))
        self.discovered_employees = len(users)
        for identifier in sorted(users):
            self._user(result, identifier)
            self._progress('employees',result)
        self._ancestors(result)
        self._progress('collected',result)
        result.coverage_status = "complete" if self.coverage_verified and not groups and not result.pending and root is None else "incomplete" if groups or result.pending else "unknown"
        return result

    def _user(self, result, identifier):
        verified_detail = None
        try:
            raw=self.api.detail('user',identifier)
            if raw.get('user_id')!=identifier: raise RuntimeError('FEISHU_ID_MISMATCH')
            verified_detail = raw
            mobile = MobileState.from_detail(raw)
            if mobile in (MobileState.HIDDEN, MobileState.OMITTED):
                result.unavailable_mobiles[identifier] = mobile.readability
            if result.detail_keys is not None:
                result.detail_keys[('employee', identifier)] = set(raw)
            result.employees[identifier] = normalize_user(raw, self.custom_mappings, self.employee_type_options)
        except (RuntimeError, KeyError, TypeError) as exc:
            if verified_detail is not None:
                email, state = enterprise_email_fact(verified_detail)
                if email is None:
                    result.unavailable_emails[identifier] = state
                seats, state = seat_names_fact(verified_detail)
                if not seats:
                    result.unavailable_seats[identifier] = state
            result.pending.append(("employee", identifier))
            if isinstance(exc, UserDetailFailure):
                result.pending_messages[('employee', identifier)] = exc.message
            result.pending_reasons[('employee', identifier)] = str(exc) if str(exc).startswith('FEISHU_') else 'FEISHU_REQUIRED_FIELD_INVALID'

    def _ancestors(self, result):
        queue = [d["parent_id"] for d in result.departments.values() if d["parent_id"]]
        queue.extend(d for u in result.employees.values() for d in (u['department_ids'] or []))
        visited = set(result.departments)
        while queue:
            identifier = queue.pop()
            if identifier in visited:
                continue
            visited.add(identifier)
            if identifier == '0':
                result.departments['0'] = {'id':'0','feishu_department_id':'0','parent_id':None,'name':'组织','status':'active','sync_quality':'complete','is_root':True}
                continue
            try:
                department = self._department(identifier)
                result.departments[identifier] = department
                if department["parent_id"]:
                    queue.append(department["parent_id"])
            except FeishuRequestFailure:
                raise
            except RuntimeError:
                result.pending.append(("department", identifier))

    def event(self, event_type, identifier):
        result = Candidate(detail_keys={})
        if ".user." in event_type:
            self._user(result, identifier)
        else:
            try:
                result.departments[identifier] = self._department(identifier, result.detail_keys)
            except RuntimeError:
                result.pending.append(("department", identifier))
        self._ancestors(result)
        return result

"""SDK 1.7.3 同步长连接独立进程。回调仅校验和短事务入箱。"""
from datetime import datetime, timezone
from app.feishu.events import receive, EVENT_TYPES
from app.feishu.health import observe, start_event_monitor
from app.persistence.repositories import SqlSyncJobRepository


class Listener:
    def __init__(self,sessions,settings): self.sessions,self.settings=sessions,settings

    def starting(self):
        start_event_monitor(self.sessions)
        observe(self.sessions,'degraded')
        if self.settings.feishu_reconcile_on_startup:
            self._reconcile('listener:startup')

    def _reconcile(self,reason):
        try:
            SqlSyncJobRepository(self.sessions).submit('reconcile',None,reason,datetime.now(timezone.utc).replace(tzinfo=None))
        except RuntimeError as exc:
            # 初始化前不提交普通核对，收件入口也会跳过这一阶段的事件。
            # 由仓储在锁内判断状态，避免先查状态再提交的竞态。
            if str(exc) != 'INITIALIZATION_INCOMPLETE':
                raise

    def reconnecting(self): observe(self.sessions,'degraded')

    def reconnected(self):
        if self.settings.feishu_reconcile_on_reconnect:
            self._reconcile('listener:reconnected')
        observe(self.sessions,'connected')

    def receive(self,payload):
        result=receive(self.sessions,payload,self.settings.feishu_app_id,self.settings.feishu_tenant_key)
        if result is not None:
            observe(self.sessions,'connected')
        return result


def event_dispatcher(listener):
    import lark_oapi as lark
    builder = lark.EventDispatcherHandler.builder('', '')

    def callback(data):
        # CustomizedEvent keeps the decoded business dictionary, including explicit nulls.
        try:
            listener.receive({'header': vars(data.header), 'event': data.event})
        except Exception:
            # SDK 会记录回调异常的字符串；数据库异常可能包含绑定参数。
            raise RuntimeError('CONTACT_EVENT_RECEIVE_FAILED') from None

    for name in EVENT_TYPES:
        builder.register_p2_customized_event(name, callback)
    return builder.build()


def main():
    from app.config import get_settings
    from app.dependencies import get_runtime
    settings,runtime=get_settings(),get_runtime()
    if not runtime or not settings.feishu_app_id or not settings.feishu_app_secret or not settings.feishu_tenant_key:
        raise SystemExit('长连接未配置：需要数据库、会话密钥、飞书应用与租户配置')
    from app.feishu.binding import bind_connection
    bind_connection(runtime.sessions,settings.feishu_app_id,settings.feishu_tenant_key)
    import lark_oapi as lark
    listener=Listener(runtime.sessions,settings)
    client=lark.ws.Client(settings.feishu_app_id,settings.feishu_app_secret.get_secret_value(),event_handler=event_dispatcher(listener),log_level=lark.LogLevel.ERROR)
    client.on_reconnecting=listener.reconnecting
    client.on_reconnected=listener.reconnected
    listener.starting()
    # 首次连接没有公开通知；不读取私有字段，也不虚报 connected。
    client.start()


if __name__=='__main__': main()

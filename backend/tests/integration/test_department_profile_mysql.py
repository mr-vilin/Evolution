from types import SimpleNamespace

from app.directory.details import department_details
from app.persistence.models import SyncJob
from app.persistence.read_service import SqlReadService
from app.sync.collector import Collector
from app.sync.worker import utcnow
from test_contact_event_history import deliver, worker_for


def test_full_subtree_and_event_maintain_department_profile(mysql_sessions):
    raw = {'name': '研发', 'open_department_id': 'd', 'parent_department_id': '0', 'status': {'is_deleted': False},
           'leaders': [{'leaderID': 'a', 'leaderType': 1}, {'leaderID': 'b', 'leaderType': 2}], 'chat_id': 'oc1'}

    class DirectoryAPI:
        def pages(self, resource, **params):
            if resource == 'scopes':
                yield {'department_ids': ['d']}
            else:
                yield {'items': []}

        def detail(self, kind, identifier):
            assert (kind, identifier) == ('department', 'd')
            return raw.copy()

    worker = worker_for(mysql_sessions, Collector(DirectoryAPI()))
    runtime = SimpleNamespace(sessions=mysql_sessions, reads=SqlReadService(mysql_sessions, 'test-secret'))

    def sync(kind):
        job, _ = worker.jobs.submit(kind, 'd' if kind == 'subtree' else None, 'test', utcnow())
        assert worker.step()
        with mysql_sessions() as db:
            assert db.get(SyncJob, job.id).status == 'succeeded'
        return department_details(runtime, 'd')[0]

    profile = sync('full')
    assert [(x['user_id'], x['leader_type']) for x in profile['leaders']] == [('a', 1), ('b', 2)]
    assert profile['chat_id'] == 'oc1'
    raw.update(leaders=[{'leader_id': 'b', 'leader_type': 1}], chat_id='oc2')
    profile = sync('subtree')
    assert [(x['user_id'], x['leader_type']) for x in profile['leaders']] == [('b', 1)]
    assert profile['chat_id'] == 'oc2'
    del raw['leaders'], raw['chat_id']
    profile = sync('subtree')
    assert profile['leaders'][0]['user_id'] == 'b' and profile['chat_id'] == 'oc2'
    raw.update(leaders=[], chat_id='')
    for _ in range(2):
        deliver(mysql_sessions, 'profile-change', {'chat_id': 'oc2'}, {'open_department_id': 'd', 'chat_id': ''}, 1000)
        worker.step()
        profile = department_details(runtime, 'd')[0]
        assert profile['leaders'] == [] and profile['leaders_collected']
        assert profile['chat_status'] == 'not_set'

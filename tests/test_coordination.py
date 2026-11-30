import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import threading

import httpx
import pytest

from litterature_assistant.core import PipelineError, load_json, save_json
from litterature_assistant.coordination import CoordinationLost, analysis_guard, check_ownership, recover_lock
from litterature_assistant.pipeline import run
from test_pipeline import cfg, FakeAgent
from test_review import seed


class Server:
    def __init__(self):
        self.lock = threading.Lock()
        self.exists = False
        self.folder_exists = False
        self.owner = None
        self.offline = False
        self.calls = []

    def handle(self, request):
        with self.lock:
            self.calls.append((request.method, request.url.path))
            if self.offline:
                raise httpx.ConnectError('offline', request=request)
            if request.url.path in ('/', '/coordination'):
                if request.method == 'MKCOL':
                    self.folder_exists = True
                    return httpx.Response(201)
                assert request.method == 'PROPFIND'
                if request.url.path == '/coordination' and not self.folder_exists:
                    return httpx.Response(404)
                return httpx.Response(207, content=(
                    b'<multistatus xmlns="DAV:"><response><propstat><prop><resourcetype>'
                    b'<collection/></resourcetype></prop></propstat></response></multistatus>'))
            if request.method == 'MKCOL':
                if self.exists:
                    return httpx.Response(405)
                self.exists = True
                return httpx.Response(201)
            if request.method == 'PROPFIND':
                return httpx.Response(207 if self.exists else 404)
            if request.method == 'PUT':
                self.owner = json.loads(request.content)
                return httpx.Response(201)
            if request.method == 'GET':
                return httpx.Response(200, json=self.owner) if self.owner else httpx.Response(404)
            if request.method == 'DELETE':
                self.exists, self.owner = False, None
                return httpx.Response(204)
            raise AssertionError(request.method)


@pytest.fixture
def server(cfg, monkeypatch):
    cfg['coordination'] = {'enabled': True, 'url': 'https://cloud.example/coordination',
                           'username': 'reader', 'app_password': 'test-only'}
    result = Server()
    client = httpx.Client
    monkeypatch.setattr('litterature_assistant.coordination.httpx.Client',
                        lambda **kw: client(transport=httpx.MockTransport(result.handle), **kw))
    return result


def test_two_computers_cannot_acquire_even_on_different_local_disks(cfg, server):
    peer = dict(cfg, data_dir=cfg['root'] / 'peer-data', runtime_dir=cfg['root'] / 'peer-runtime')
    def competing():
        with pytest.raises(PipelineError, match='Another computer'):
            with analysis_guard(peer):
                pytest.fail('A second computer acquired the reservation')
    with analysis_guard(cfg):
        owner = server.owner.copy()
        with ThreadPoolExecutor() as pool:
            pool.submit(competing).result()
        assert server.owner == owner
        save_json(cfg['data_dir'] / 'result.json', {'owned': True})
    assert not server.exists
    assert not (cfg['runtime_dir'] / 'coordination-receipt.json').exists()
    with analysis_guard(peer):
        assert server.owner['device_id'] != owner['device_id']


def test_network_loss_stops_writes_and_retains_reservation(cfg, server):
    target = cfg['data_dir'] / 'result.json'
    save_json(target, {'old': True})
    with pytest.raises(CoordinationLost):
        with analysis_guard(cfg):
            server.offline = True
            save_json(target, {'unverified': True})
    assert load_json(target) == {'old': True}
    assert server.exists
    assert (cfg['runtime_dir'] / 'coordination-receipt.json').exists()
    server.offline = False
    recover_lock(cfg)
    assert not server.exists
    with analysis_guard(cfg):
        save_json(target, {'new': True})
    assert load_json(target) == {'new': True}


def test_changed_owner_never_gets_deleted_or_published_over(cfg, server):
    with pytest.raises(CoordinationLost):
        with analysis_guard(cfg):
            server.owner = {'token': 'different-owner'}
            check_ownership(force=True)
    assert server.exists and server.owner['token'] == 'different-owner'
    with pytest.raises(CoordinationLost):
        recover_lock(cfg)
    assert server.exists


def test_pipeline_checks_remote_owner_before_any_agent_or_state_mutation(cfg, server):
    seed(cfg)
    before = (cfg['data_dir'] / 'state.json').read_bytes()
    agent = FakeAgent(cfg)
    server.exists = True
    with pytest.raises(PipelineError, match='Another computer'):
        run(cfg, date(2026, 10, 2), collect=False, only_day='2026-10-02', agent=agent)
    assert not agent.calls
    assert (cfg['data_dir'] / 'state.json').read_bytes() == before


def test_shared_marker_prevents_unconfigured_peer_from_running(cfg, server):
    with analysis_guard(cfg):
        pass
    cfg.pop('coordination')
    with pytest.raises(PipelineError, match='Configure the Nextcloud'):
        with analysis_guard(cfg):
            pytest.fail('An unconfigured peer bypassed coordination')


def test_owner_receipt_survives_ambiguous_acquisition(cfg, server):
    server.offline = True
    with pytest.raises(CoordinationLost):
        with analysis_guard(cfg):
            pass
    assert (cfg['runtime_dir'] / 'coordination-receipt.json').exists()
    server.offline = False
    recover_lock(cfg)  # Server confirms that the collection was never created.
    assert not (cfg['runtime_dir'] / 'coordination-receipt.json').exists()


def test_lost_connection_during_reading_cannot_replace_previous_result(cfg, server):
    seed(cfg)
    before = (cfg['vault_dir'] / '2026-10-02/A terrain paper.md').read_bytes()
    class OfflineAgent(FakeAgent):
        def ask(self, *args, **kwargs):
            answer = super().ask(*args, **kwargs)
            server.offline = True
            return answer
    with pytest.raises(CoordinationLost):
        run(cfg, date(2026, 10, 2), collect=False, only_day='2026-10-02', agent=OfflineAgent(cfg))
    assert (cfg['vault_dir'] / '2026-10-02/A terrain paper.md').read_bytes() == before
    assert 'result' not in next(iter(load_json(cfg['data_dir'] / 'state.json')['papers'].values()))
    assert server.exists


def test_configuration_preserves_notes_connection_and_keeps_secret_private(cfg, server, monkeypatch):
    import tomllib
    from litterature_assistant.coordination import configure_nextcloud
    monkeypatch.delenv('NEXTCLOUD_APP_PASSWORD', raising=False)
    monkeypatch.setattr('litterature_assistant.coordination.getpass.getpass', lambda prompt: 'new-test-password')
    before = tomllib.loads(cfg['config_path'].read_text())
    configure_nextcloud(cfg)
    after = tomllib.loads(cfg['config_path'].read_text())
    assert after['vault_dir'] == before['vault_dir']
    assert after['agent'] == before['agent']
    assert after['coordination']['enabled'] is True
    assert after['coordination']['app_password'] == 'new-test-password'
    assert cfg['config_path'].stat().st_mode & 0o777 == 0o600
    assert 'password' not in (cfg['data_dir'] / 'analysis-coordination.json').read_text()
    assert server.calls == [('PROPFIND', '/coordination'), ('PROPFIND', '/'),
                            ('MKCOL', '/coordination'), ('PROPFIND', '/coordination')]
    server.calls.clear()
    configure_nextcloud(cfg)
    assert server.calls == [('PROPFIND', '/coordination')]


@pytest.mark.parametrize(('status', 'message'), [
    (401, 'rejected the username or app password'),
    (403, 'denied access'),
    (302, 'endpoint redirects'),
])
def test_setup_explains_http_failure_without_saving_credential(cfg, monkeypatch, status, message):
    from litterature_assistant.coordination import configure_nextcloud
    before = cfg['config_path'].read_bytes()
    attempts = []
    client = httpx.Client

    def reject(request):
        attempts.append(request.method)
        return httpx.Response(status, content=b'secret in error body',
                              headers={'Location': 'https://other.example/'})

    monkeypatch.setattr('litterature_assistant.coordination.getpass.getpass', lambda prompt: 'test-password')
    monkeypatch.setattr('litterature_assistant.coordination.httpx.Client',
                        lambda **kw: client(transport=httpx.MockTransport(reject), **kw))
    with pytest.raises(PipelineError, match=message) as error:
        configure_nextcloud(cfg, url='https://cloud.example/coordination', username='reader')
    assert f'HTTP {status}' in str(error.value)
    assert 'secret in error body' not in str(error.value)
    assert cfg['config_path'].read_bytes() == before
    assert attempts == ['PROPFIND']


def test_configured_peer_cannot_overwrite_queued_conversation(cfg, server):
    from litterature_assistant.paper_workspace import enqueue_analysis, chat_path
    from test_paper_workspace import DAY, worker_ready
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key, 'Question on the first PC', mode='discuss')
    original = chat_path(cfg, key).read_bytes()
    peer = dict(cfg, runtime_dir=cfg['root'] / 'peer-runtime')
    worker_ready(peer)
    with pytest.raises(PipelineError, match='request on another computer'):
        enqueue_analysis(peer, DAY, key, 'Question on the second PC', mode='discuss')
    assert chat_path(cfg, key).read_bytes() == original

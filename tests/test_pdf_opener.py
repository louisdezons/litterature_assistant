import threading
import time

import httpx
import pytest

from litterature_assistant import pdf_opener as opener
from litterature_assistant.core import PipelineError, load_json, save_json
from litterature_assistant.personal_notes import note_id
from litterature_assistant.review import decide
from litterature_assistant.web import ReviewServer
from test_pipeline import cfg, make_pdf
from test_review import seed


def test_native_open_uses_original_pdf_and_no_shell(cfg, monkeypatch):
    _, key = seed(cfg)
    path = opener.pdf_path(cfg, key)
    before = path.read_bytes()
    calls = []
    monkeypatch.setattr(opener.sys, 'platform', 'darwin')
    monkeypatch.setattr(opener.subprocess, 'run', lambda args, **kw: calls.append((args, kw)))
    assert opener.request_open(cfg, key) == {'opened': True}
    assert calls[0][0] == ['/usr/bin/open', str(path)]
    assert 'shell' not in calls[0][1]
    assert path.read_bytes() == before


def test_opener_rejects_unknown_missing_discarded_and_outside_files(cfg, tmp_path):
    _, key = seed(cfg, pdf=False)
    with pytest.raises(PipelineError, match='No saved PDF'):
        opener.pdf_path(cfg, key)
    with pytest.raises(PipelineError, match='Invalid paper key'):
        opener.pdf_path(cfg, '../../outside')
    unknown = 'f' * 20
    make_pdf(cfg['data_dir'] / 'papers' / unknown / 'paper.pdf')
    with pytest.raises(PipelineError, match='No saved PDF'):
        opener.pdf_path(cfg, unknown)
    outside = tmp_path / 'private.pdf'
    make_pdf(outside)
    target = cfg['data_dir'] / 'papers' / key / 'paper.pdf'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside)
    with pytest.raises(PipelineError, match='outside'):
        opener.pdf_path(cfg, key)
    target.unlink()
    decide(cfg, key, 'discard')
    with pytest.raises(PipelineError, match='discarded'):
        opener.pdf_path(cfg, key)


def docker(monkeypatch):
    monkeypatch.setattr(opener.sys, 'platform', 'linux')
    monkeypatch.delenv('DISPLAY', raising=False)
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)


class Viewer:
    def __init__(self, code=None):
        self.code = code

    def wait(self, timeout):
        if self.code is None:
            raise opener.subprocess.TimeoutExpired('viewer', timeout)
        return self.code

    def poll(self):
        return self.code


@pytest.mark.parametrize('viewer, expected', [(None, 'xdg-open'), ('evince', 'evince')])
def test_linux_desktop_opens_configured_viewer_without_shell(cfg, monkeypatch, viewer, expected):
    _, key = seed(cfg)
    path = opener.pdf_path(cfg, key)
    monkeypatch.setattr(opener.sys, 'platform', 'linux')
    monkeypatch.setenv('WAYLAND_DISPLAY', 'wayland-0')
    monkeypatch.setattr(opener.shutil, 'which', lambda name: f'/usr/bin/{name}')
    calls = []
    # A viewer that stays open until its window closes is still a success.
    monkeypatch.setattr(opener.subprocess, 'Popen', lambda args, **kw: calls.append((args, kw)) or Viewer())
    monkeypatch.setattr(opener, '_viewers', [])
    assert opener.request_open(dict(cfg, pdf_viewer=viewer) if viewer else cfg, key) == {'opened': True}
    assert calls[0][0] == [f'/usr/bin/{expected}', str(path)]
    assert 'shell' not in calls[0][1]
    assert not opener.queue_dir(cfg).exists()


def test_missing_or_failing_viewer_is_reported(cfg, monkeypatch):
    _, key = seed(cfg)
    monkeypatch.setattr(opener.sys, 'platform', 'linux')
    monkeypatch.setenv('DISPLAY', ':0')
    monkeypatch.setattr(opener.shutil, 'which', lambda name: None)
    with pytest.raises(PipelineError, match='pdf_viewer'):
        opener.open_locally(dict(cfg, pdf_viewer='absent-viewer'), key)
    monkeypatch.setattr(opener.shutil, 'which', lambda name: f'/usr/bin/{name}')
    monkeypatch.setattr(opener.subprocess, 'Popen', lambda args, **kw: Viewer(1))
    with pytest.raises(PipelineError, match='pdf_viewer'):
        opener.open_locally(cfg, key)


def test_helper_refuses_to_run_without_a_desktop(cfg, monkeypatch):
    docker(monkeypatch)
    with pytest.raises(PipelineError, match='desktop session'):
        opener.pdf_opener(cfg)


def test_queue_is_machine_local(cfg):
    assert opener.queue_dir(cfg).is_relative_to(cfg['runtime_dir'])
    assert not opener.queue_dir(cfg).is_relative_to(cfg['data_dir'])


def test_docker_request_waits_for_helper_and_cleans_up(cfg, monkeypatch):
    _, key = seed(cfg)
    docker(monkeypatch)
    calls = []
    monkeypatch.setattr(opener, 'open_locally', lambda cfg, key: calls.append(key) or {'opened': True})
    folder = opener.queue_dir(cfg)
    save_json(folder / 'heartbeat.json', {'time': time.time()})
    stopped = threading.Event()
    def worker():
        while not stopped.wait(.01):
            opener.process_requests(cfg)
    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert opener.request_open(cfg, key) == {'opened': True}
    finally:
        stopped.set()
        thread.join()
    assert calls == [key]
    assert not list((folder / 'requests').glob('*.json'))
    assert not list((folder / 'replies').glob('*.json'))


def test_expired_requests_never_open_after_restart(cfg, monkeypatch):
    _, key = seed(cfg)
    calls = []
    monkeypatch.setattr(opener, 'open_locally', lambda *args: calls.append(args))
    path = opener.queue_dir(cfg) / 'requests/old.json'
    save_json(path, {'key': key, 'expires': time.time() - 1})
    opener.process_requests(cfg)
    assert calls == []
    assert not path.exists()


def test_missing_helper_reports_error_without_queueing(cfg, monkeypatch):
    _, key = seed(cfg)
    docker(monkeypatch)
    with pytest.raises(PipelineError, match='unavailable'):
        opener.request_open(cfg, key)
    assert not (opener.queue_dir(cfg) / 'requests').exists()


def test_helper_failure_is_reported(cfg, monkeypatch):
    _, key = seed(cfg)
    def fail(*args):
        raise PipelineError('Cannot open app')
    monkeypatch.setattr(opener, 'open_locally', fail)
    folder = opener.queue_dir(cfg)
    save_json(folder / 'requests/test.json', {'key': key, 'expires': time.time() + 8})
    opener.process_requests(cfg)
    assert load_json(folder / 'replies/test.json') == {'error': 'Cannot open app'}


def test_opener_http_requires_token_and_supports_independent_notes(cfg, monkeypatch):
    state, key = seed(cfg)
    day = '2026-10-01'
    name = 'My independent note.md'
    (cfg['vault_dir'] / day / name).write_text('My notes.')
    save_json(cfg['data_dir'] / 'personal-note-links.json', {day: {name: {'paper': state['papers'][key]['paper']}}})
    calls = []
    monkeypatch.setattr(opener, 'request_open', lambda cfg, key: calls.append(key) or {'opened': True})
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin) as client:
                headers = {'Origin': server.origin, 'X-Review-Token': server.token}
                assert client.post('/api/pdf/open', json={'key': key}).status_code == 403
                assert calls == []
                assert client.post('/api/pdf/open', json={'key': key}, headers=headers).json() == {'opened': True}
                assert client.post('/api/pdf/open', json={'day': day, 'note': note_id(day, name)}, headers=headers).json() == {'opened': True}
                assert calls == [key, key]
                assert client.post('/api/pdf/open', json={'path': '/etc/passwd'}, headers=headers).status_code == 400
        finally:
            server.shutdown()
            thread.join()

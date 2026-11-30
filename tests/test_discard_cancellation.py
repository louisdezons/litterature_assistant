"""Exercise discard while a real subprocess is holding the analysis lock."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import os
import sys
import threading
import time

import pytest

from litterature_assistant.cancellation import cancellable_analysis, run_codex
from litterature_assistant.core import load_json, run_lock, save_json
from litterature_assistant.notes import daily_notes
from litterature_assistant.paper_workspace import analysis_job, enqueue_analysis, run_requested_analysis
from litterature_assistant.pipeline import run
from litterature_assistant.review import request_discard
from litterature_assistant.web import remove_empty_days
from test_pipeline import cfg, FakeAgent, make_pdf
from test_review import seed
from test_paper_workspace import DAY, worker_ready


def wait_for(path):
    deadline = time.monotonic() + 5
    while not path.exists():
        assert time.monotonic() < deadline, 'Analysis subprocess did not start'
        time.sleep(.02)


class BlockingAgent(FakeAgent):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.pid_path = cfg['data_dir'] / 'test-cli-pid'
        self.stopped = threading.Event()

    def ask(self, prompt, schema, images=None):
        if not self.stopped.is_set():
            script = ('import os, pathlib, signal, time; '
                      'signal.signal(signal.SIGTERM, signal.SIG_IGN); '
                      f'pathlib.Path({str(self.pid_path)!r}).write_text(str(os.getpid())); '
                      'time.sleep(30)')
            try:
                run_codex([sys.executable, '-c', script], input='test', timeout=40)
            finally:
                self.stopped.set()
        return super().ask(prompt, schema, images)


def assert_stopped(agent):
    assert agent.stopped.is_set()
    with pytest.raises(ProcessLookupError):
        os.kill(int(agent.pid_path.read_text()), 0)


def test_discard_running_day_stops_cli_before_cleanup_and_continues(cfg, monkeypatch):
    state, key = seed(cfg)
    other = 'b' * 20
    state['papers'][other] = {'paper': dict(state['papers'][key]['paper'], key=other, title='Next paper'),
                              'status': 'queued'}
    state['digests'][DAY].append(other)
    save_json(cfg['data_dir'] / 'state.json', state)
    make_pdf(cfg['data_dir'] / 'papers' / other / 'paper.pdf')
    daily_notes(cfg, state)
    agent = BlockingAgent(cfg)
    import litterature_assistant.review as review
    original = review.purge_discarded

    def checked_purge(cfg, state):
        if state['papers'][key]['status'] == 'discarded':
            assert_stopped(agent)
        original(cfg, state)

    monkeypatch.setattr(review, 'purge_discarded', checked_purge)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(run, cfg, date.fromisoformat(DAY), collect=False, only_day=DAY, agent=agent)
        wait_for(agent.pid_path)
        result = request_discard(cfg, key)
        assert result['review'] == 'discarded'
        report = future.result(timeout=10)
    assert report['complete'] == 1
    saved = load_json(cfg['data_dir'] / 'state.json')
    assert saved['papers'][other]['status'] == 'complete'
    assert saved['papers'][key]['status'] == 'discarded'
    assert not (cfg['data_dir'] / 'papers' / key).exists()
    with run_lock(cfg['runtime_dir']):
        pass


def test_discard_running_single_paper_clears_job_and_unlocks_cleanup(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)
    agent = BlockingAgent(cfg)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(run_requested_analysis, cfg, key, agent)
        wait_for(agent.pid_path)
        request_discard(cfg, key)
        future.result(timeout=10)
    assert_stopped(agent)
    assert analysis_job(cfg)['status'] == 'idle'
    assert not (cfg['data_dir'] / 'papers' / key).exists()
    assert DAY in remove_empty_days(cfg)['removed']


def test_discard_queued_paper_never_starts_agent(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)
    request_discard(cfg, key)
    agent = FakeAgent(cfg)
    run_requested_analysis(cfg, key, agent)
    assert agent.calls == 0
    assert analysis_job(cfg)['status'] == 'idle'


def test_discard_other_paper_resumes_current_analysis(cfg):
    state, key = seed(cfg)
    other = 'c' * 20
    state['papers'][other] = {'paper': dict(state['papers'][key]['paper'], key=other, title='Other paper'),
                              'status': 'queued'}
    state['digests'][DAY].append(other)
    save_json(cfg['data_dir'] / 'state.json', state)
    daily_notes(cfg, state)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)
    agent = BlockingAgent(cfg)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(run_requested_analysis, cfg, key, agent)
        wait_for(agent.pid_path)
        request_discard(cfg, other)
        future.result(timeout=10)
    assert_stopped(agent)
    saved = load_json(cfg['data_dir'] / 'state.json')
    assert saved['papers'][key]['status'] == 'complete'
    assert saved['papers'][other]['status'] == 'discarded'
    assert analysis_job(cfg)['status'] == 'complete'


def test_timeout_also_reaps_cli(cfg):
    with cancellable_analysis(cfg):
        import subprocess
        with pytest.raises(subprocess.TimeoutExpired):
            run_codex([sys.executable, '-c', 'import time; time.sleep(30)'], input='', timeout=.1)


def test_discard_during_digest_preview_leaves_last_day_empty(cfg):
    state, key = seed(cfg)
    state['papers'][key]['paper']['abstract'] = 'A synthetic abstract.'
    save_json(cfg['data_dir'] / 'state.json', state)
    agent = BlockingAgent(cfg)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(run, cfg, date.fromisoformat(DAY), collect=False, only_day=DAY, agent=agent)
        wait_for(agent.pid_path)
        request_discard(cfg, key)
        report = future.result(timeout=10)
    assert_stopped(agent)
    assert report['pending'] == report['complete'] == 0
    assert DAY in remove_empty_days(cfg)['removed']


def test_codex_child_process_cannot_outlive_discard(cfg):
    import subprocess
    from litterature_assistant.cancellation import AnalysisCancelled
    pid_path = cfg['data_dir'] / 'child-pid'
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    child = ('import os, pathlib, signal, time; '
             'signal.signal(signal.SIGTERM, signal.SIG_IGN); '
             f'pathlib.Path({str(pid_path)!r}).write_text(str(os.getpid())); '
             'time.sleep(30)')
    parent = f'import subprocess, sys; subprocess.Popen([sys.executable, "-c", {child!r}])'

    def execute():
        with cancellable_analysis(cfg):
            run_codex([sys.executable, '-c', parent], input='', timeout=40)

    with ThreadPoolExecutor() as pool:
        future = pool.submit(execute)
        wait_for(pid_path)
        save_json(cfg['data_dir'] / 'discard-requests' / 'test.json', {})
        with pytest.raises(AnalysisCancelled):
            future.result(timeout=6)
    # Reparented children may briefly remain as zombies until the OS reaps them.
    result = subprocess.run(['ps', '-o', 'stat=', '-p', pid_path.read_text()], capture_output=True, text=True)
    assert not result.stdout.strip() or result.stdout.strip().startswith('Z')


def test_cross_process_analysis_lease_recovers_after_crash(cfg):
    import subprocess
    from litterature_assistant.cancellation import analysis_lock
    from litterature_assistant.core import PipelineError
    ready = cfg['runtime_dir'] / 'lease-ready'
    script = ('from pathlib import Path; import time; '
              'from litterature_assistant.cancellation import analysis_lock; '
              f'lock=analysis_lock(Path({str(cfg["runtime_dir"])!r})); '
              f'lock.__enter__(); Path({str(ready)!r}).touch(); time.sleep(30)')
    env = dict(os.environ, PYTHONPATH=str(__import__('pathlib').Path(__file__).resolve().parents[1] / 'src'))
    process = subprocess.Popen([sys.executable, '-c', script], env=env)
    try:
        wait_for(ready)
        with pytest.raises(PipelineError, match='already active'):
            with analysis_lock(cfg['runtime_dir']):
                pytest.fail('A second process acquired the active lease')
    finally:
        process.kill()
        process.wait()
    with analysis_lock(cfg['runtime_dir']):
        assert (cfg['runtime_dir'] / 'analysis-lease').exists()
    assert not (cfg['runtime_dir'] / 'analysis-lease').exists()


def test_discard_waits_for_analysis_even_without_shared_flock(cfg, monkeypatch):
    from contextlib import nullcontext
    import litterature_assistant.review as review
    _, key = seed(cfg)
    worker_ready(cfg)
    enqueue_analysis(cfg, DAY, key)
    agent = BlockingAgent(cfg)
    # Simulate Docker's flock domain being separate from the Mac worker's.
    monkeypatch.setattr(review, 'run_lock', lambda data: nullcontext())
    with ThreadPoolExecutor() as pool:
        future = pool.submit(run_requested_analysis, cfg, key, agent)
        wait_for(agent.pid_path)
        request_discard(cfg, key)
        future.result(timeout=10)
    assert_stopped(agent)
    assert not (cfg['data_dir'] / 'papers' / key).exists()
    assert analysis_job(cfg)['status'] == 'idle'


def test_remote_lock_is_not_stolen_after_missed_heartbeat(cfg):
    from litterature_assistant.cancellation import analysis_lock
    from litterature_assistant.core import PipelineError
    lock = cfg['runtime_dir'] / 'analysis-lease'
    owner = lock / 'remote.json'
    save_json(owner, {'host': 'another-machine', 'pid': 123})
    os.utime(owner, (0, 0))
    with pytest.raises(PipelineError, match='already active'):
        with analysis_lock(cfg['runtime_dir']):
            pytest.fail('A remote owner was assumed dead without stopping its CLI')
    assert owner.exists()

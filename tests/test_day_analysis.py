import copy
import threading

import httpx
import pytest

from litterature_assistant.core import PipelineError, load_json, save_json
from litterature_assistant.day_analysis import day_job, device_id, enqueue_day, job_path, run_day_request
from litterature_assistant.paper_workspace import conversation, enqueue_analysis, run_requested_analysis
from litterature_assistant.web import ReviewServer
from test_pipeline import cfg, FakeAgent
from test_review import seed
from test_paper_workspace import DAY, ChatAgent, worker_ready


def test_day_queue_is_local_and_preserves_backend(cfg, monkeypatch):
    import litterature_assistant.pipeline as pipeline
    state, key = seed(cfg)
    worker_ready(cfg)
    job = enqueue_day(cfg, DAY)
    assert job['device_id'] == device_id(cfg)
    assert job_path(cfg).is_relative_to(cfg['runtime_dir'])
    assert day_job(cfg)['status'] == 'running'
    with pytest.raises(PipelineError, match='already active'):
        enqueue_day(cfg, DAY)
    calls = []
    def run(config, end, **kwargs):
        calls.append((config['agent'], end, kwargs))
        state['papers'][key]['status'] = 'complete'
        save_json(cfg['data_dir'] / 'state.json', state)
    monkeypatch.setattr(pipeline, 'run', run)
    run_day_request(cfg)
    assert calls[0][0] == cfg['agent']
    assert calls[0][2]['only_day'] == DAY and calls[0][2]['collect'] is False
    assert day_job(cfg)['status'] == 'complete'
    run_day_request(cfg)
    assert len(calls) == 1


def test_other_device_cannot_consume_day_or_paper_request(cfg):
    _, key = seed(cfg)
    worker_ready(cfg)
    peer = dict(cfg, runtime_dir=cfg['root'] / 'other-runtime')
    assert device_id(peer) != device_id(cfg)
    worker_ready(peer)
    enqueue_day(cfg, DAY)
    # Even accidentally copying a queue must not let another device claim it.
    save_json(job_path(peer), load_json(job_path(cfg)))
    run_day_request(peer, agent=FakeAgent(peer))
    assert load_json(job_path(peer))['phase'] == 'queued'
    assert load_json(cfg['data_dir'] / 'state.json')['papers'][key]['status'] == 'queued'
    save_json(job_path(cfg), {'status': 'idle'})
    enqueue_analysis(cfg, DAY, key)
    run_requested_analysis(peer, key, ChatAgent(peer))
    assert conversation(cfg, DAY, key)['status'] == 'queued'


def test_pending_count_only_counts_selected_day_and_recovers_interruption(cfg):
    state, key = seed(cfg)
    extra = 'b' * 20
    state['papers'][extra] = copy.deepcopy(state['papers'][key])
    state['papers'][extra]['paper']['key'] = extra
    state['digests']['2026-10-01'].append(extra)
    save_json(cfg['data_dir'] / 'state.json', state)
    worker_ready(cfg)
    enqueue_day(cfg, DAY)
    run_day_request(cfg, agent=FakeAgent(cfg))
    assert day_job(cfg)['status'] == 'complete'
    assert load_json(cfg['data_dir'] / 'state.json')['papers'][extra]['status'] == 'queued'
    job = enqueue_day(cfg, DAY)
    save_json(job_path(cfg), dict(job, phase='reading'))
    run_day_request(cfg, agent=FakeAgent(cfg))
    assert day_job(cfg)['status'] == 'incomplete'
    assert 'interrupted' in day_job(cfg)['message']


def test_day_endpoint_queues_locally_and_requires_origin(cfg, monkeypatch):
    seed(cfg)
    worker_ready(cfg)
    monkeypatch.setattr(ReviewServer, 'ensure_worker', lambda self: None)
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin, trust_env=False) as client:
                assert client.post('/api/analyze', json={'day': DAY}).status_code == 403
                headers = {'Origin': server.origin, 'X-Review-Token': server.token}
                result = client.post('/api/analyze', json={'day': DAY}, headers=headers)
                assert result.status_code == 200
                assert result.json()['device_id'] == device_id(cfg)
                assert client.get('/api/days').json()['job']['phase'] == 'queued'
                assert client.post('/api/analyze', json={'day': DAY}, headers=headers).status_code == 409
        finally:
            server.shutdown()
            thread.join()

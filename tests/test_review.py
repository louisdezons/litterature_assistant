from datetime import date
import json
from pathlib import Path
import threading

import httpx
import pytest

from litterature_assistant.core import PipelineError, load_json, save_json, run_lock
from litterature_assistant.documents import fetch_pdf
from litterature_assistant.pipeline import run
from litterature_assistant.review import change_arxiv_link, decide, library_pdf, retry_feedback
from litterature_assistant.scholar import normalize_digest, rate_paper
from litterature_assistant.notes import daily_notes
from litterature_assistant.web import ReviewServer, day_data, render_markdown
from litterature_assistant.arxiv import arxiv_id, add_paper, fetch_metadata
from test_pipeline import cfg, FakeAgent, make_pdf


def seed(cfg, pdf=True):
    paper = normalize_digest([{'paper_id': 123, 'title': 'A terrain paper', 'arxiv_id': '2504.08385'}])[0]
    key = paper['key']
    state = {'papers': {key: {'paper': paper, 'status': 'queued'}},
             'digests': {'2026-10-01': [key], '2026-10-02': [key]}, 'last_collection': None}
    save_json(cfg['data_dir'] / 'state.json', state)
    if pdf:
        make_pdf(cfg['data_dir'] / 'papers' / key / 'paper.pdf')
    daily_notes(cfg, state)
    return state, key


def test_initial_analysis_never_writes_downloaded_pdf(cfg, monkeypatch, tmp_path):
    import litterature_assistant.pipeline as pipeline
    source = tmp_path / 'source.pdf'
    make_pdf(source)
    content = source.read_bytes()
    state, key = seed(cfg, pdf=False)
    destinations = []
    def fetch(url, destination, cfg):
        destinations.append(destination)
        return content
    monkeypatch.setattr(pipeline, 'fetch_pdf', fetch)
    report = run(cfg, date(2026, 10, 2), collect=False, only_day='2026-10-02', agent=FakeAgent(cfg))
    assert report['complete'] == 1
    assert destinations == [None]
    assert not list(cfg['data_dir'].rglob('*.pdf'))
    assert list((cfg['data_dir'] / 'papers' / key / 'visuals').glob('*.png'))
    note = (cfg['vault_dir'] / '2026-10-02' / 'A terrain paper.md').read_text()
    assert 'PDF not saved locally' in note and 'https://arxiv.org/pdf/2504.08385#page=1' in note


def test_download_memory_and_size_limit(cfg, monkeypatch, tmp_path):
    import litterature_assistant.documents as documents
    sample = tmp_path / 'source.pdf'
    make_pdf(sample)
    content = sample.read_bytes()
    client = httpx.Client
    monkeypatch.setattr(documents.httpx, 'Client', lambda **kw: client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=content)), **kw))
    assert fetch_pdf('https://arxiv.org/pdf/2504.08385', None, cfg) == content
    assert not list(cfg['data_dir'].rglob('*.pdf'))
    cfg['max_pdf_mb'] = 0
    with pytest.raises(PipelineError, match='exceeds'):
        fetch_pdf('https://arxiv.org/pdf/2504.08385', tmp_path / 'saved.pdf', cfg)
    assert not (tmp_path / 'saved.pdf').exists()
    assert not (tmp_path / 'saved.download').exists()


def test_save_library_idempotent_and_feedback_opt_in(cfg, monkeypatch):
    import litterature_assistant.scholar as scholar
    _, key = seed(cfg)
    ratings = []
    monkeypatch.setattr(scholar, 'rate_paper', lambda cfg, paper, value: ratings.append((paper['scholar_id'], value)))
    decide(cfg, key, 'keep')
    assert library_pdf(cfg, key).is_file() and ratings == []
    decide(cfg, key, 'keep', True)
    assert ratings == [('123', 1)]
    assert load_json(cfg['data_dir'] / 'state.json')['papers'][key]['feedback']['status'] == 'sent'


def test_failed_download_does_not_mark_kept(cfg, monkeypatch):
    import litterature_assistant.review as review
    _, key = seed(cfg, pdf=False)
    def fail(*args):
        raise PipelineError('Network unavailable')
    monkeypatch.setattr(review, 'fetch_pdf', fail)
    with pytest.raises(PipelineError):
        decide(cfg, key, 'keep')
    assert load_json(cfg['data_dir'] / 'state.json')['papers'][key].get('review') is None


def test_saved_paper_source_and_pdf_survive_link_change_and_collection(cfg):
    state, key = seed(cfg)
    decide(cfg, key, 'keep')
    original_pdf = library_pdf(cfg, key).read_bytes()
    note = cfg['vault_dir'] / '2026-10-01' / 'A terrain paper.md'
    note.write_text(note.read_text() + '\nMy annotation.')
    result = change_arxiv_link(cfg, key, 'https://arxiv.org/pdf/2504.08385v2.pdf')
    assert result == {'url': 'https://arxiv.org/abs/2504.08385v2', 'saved': True}
    fixture = cfg['root'] / 'fixture.json'
    save_json(fixture, [{'paper_id': 123, 'title': 'A terrain paper', 'arxiv_id': '2504.08385'}])
    run(cfg, date(2026, 10, 2), fixture=fixture, collect_only=True, agent=FakeAgent(cfg))
    record = load_json(cfg['data_dir'] / 'state.json')['papers'][key]
    assert record['paper']['arxiv'] == '2504.08385v2'
    assert record['paper']['pdf_url'] == 'https://arxiv.org/pdf/2504.08385v2'
    assert record['paper']['key'] == key
    assert record['paper']['scholar_id'] == '123'
    assert record['review'] == 'kept'
    assert library_pdf(cfg, key).read_bytes() == original_pdf
    assert 'My annotation.' in note.read_text()
    for day in state['digests']:
        paper = day_data(cfg, day)['papers'][0]
        assert paper['arxiv_url'] == result['url']
        assert paper['saved']


def test_change_link_rejects_invalid_urls_and_discarded_papers(cfg):
    _, key = seed(cfg)
    before = (cfg['data_dir'] / 'state.json').read_bytes()
    with pytest.raises(PipelineError):
        change_arxiv_link(cfg, key, 'https://attacker.test/paper.pdf')
    assert (cfg['data_dir'] / 'state.json').read_bytes() == before
    decide(cfg, key, 'discard')
    with pytest.raises(PipelineError, match='unavailable'):
        change_arxiv_link(cfg, key, '2504.08385')


def test_discard_removes_every_generated_copy_and_never_resurrects(cfg):
    state, key = seed(cfg)
    folder = cfg['data_dir'] / 'papers' / key
    for path in ('visuals/visual-1.png', 'reading/cache/pages.json', 'pages/page-001.png'):
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('derived data')
    decide(cfg, key, 'keep')
    human = cfg['vault_dir'] / '2026-10-01' / 'A terrain paper.md'
    human.write_text('My introduction.\n' + human.read_text() + '\nMy annotation.')
    save_json(cfg['data_dir'] / 'digests' / '2026-10-01.json', [state['papers'][key]['paper']])
    decide(cfg, key, 'discard')
    assert not folder.exists() and not library_pdf(cfg, key).parent.exists()
    assert human.read_text().strip() == 'My introduction.\n\n\nMy annotation.'
    assert not (cfg['vault_dir'] / '2026-10-02' / 'A terrain paper.md').exists()
    assert load_json(cfg['data_dir'] / 'digests' / '2026-10-01.json') == []
    tombstone = load_json(cfg['data_dir'] / 'state.json')['papers'][key]
    assert set(tombstone['paper']) == {'key', 'scholar_id'} and 'result' not in tombstone
    fixture = cfg['root'] / 'fixture.json'
    save_json(fixture, [{'paper_id': 123, 'title': 'A terrain paper', 'arxiv_id': '2504.08385', 'abstract': 'Do not restore'}])
    report = run(cfg, date(2026, 10, 2), fixture=fixture, reanalyze=True, agent=FakeAgent(cfg))
    assert report['pending'] == 0 and report['complete'] == 0 and report['discarded'] == 1 and report['agent_calls'] == 0
    assert 'A terrain paper' not in (cfg['vault_dir'] / '2026-10-02' / 'Summary.md').read_text()
    assert not folder.exists()
    decide(cfg, key, 'discard')  # A repeated request is safe.


def test_feedback_failure_preserves_decision_and_can_retry_after_discard(cfg, monkeypatch):
    import litterature_assistant.scholar as scholar
    _, key = seed(cfg)
    def fail(*args):
        raise PipelineError('Session expired')
    monkeypatch.setattr(scholar, 'rate_paper', fail)
    result = decide(cfg, key, 'discard', True)
    assert result['review'] == 'discarded' and result['feedback']['status'] == 'failed'
    assert day_data(cfg, '2026-10-01')['feedback'][0]['key'] == key
    sent = []
    monkeypatch.setattr(scholar, 'rate_paper', lambda cfg, paper, rating: sent.append((paper['scholar_id'], rating)))
    assert retry_feedback(cfg, key)['status'] == 'sent'
    assert sent == [('123', -1)]


def test_review_and_pipeline_share_lock(cfg):
    _, key = seed(cfg)
    with run_lock(cfg['runtime_dir']):
        with pytest.raises(PipelineError, match='already active'):
            decide(cfg, key, 'discard')
    assert load_json(cfg['data_dir'] / 'state.json')['papers'][key]['status'] == 'queued'


@pytest.mark.parametrize('value,expected', [('https://arxiv.org/abs/2504.08385','2504.08385'),
    ('https://arxiv.org/pdf/2504.08385v2.pdf','2504.08385v2'), ('arXiv:hep-th/9901001','hep-th/9901001'),
    ('https://arxiv.org/abs/math.GT/0309136','math.GT/0309136')])
def test_arxiv_identifiers(value, expected):
    assert arxiv_id(value) == expected


@pytest.mark.parametrize('value', ['https://arxiv.org.attacker.test/abs/2504.08385', 'file:///etc/passwd',
    'http://127.0.0.1/private', 'https://arxiv.org@attacker.test/abs/2504.08385', 'https://arxiv.org/api/query', '../2504.08385'])
def test_arxiv_rejects_arbitrary_fetches(value):
    with pytest.raises(PipelineError):
        arxiv_id(value)


def test_arxiv_add_is_idempotent_and_survives_digest_refresh(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    paper = normalize_digest([{'title': 'Manual addition', 'arxiv_id': '2504.08385'}])[0]
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda url: paper)
    assert not add_paper(cfg, '2026-10-02', '2504.08385')['already_added']
    assert add_paper(cfg, '2026-10-02', '2504.08385')['already_added']
    fixture = cfg['root'] / 'fixture.json'
    save_json(fixture, [{'paper_id': 456, 'title': 'Recommendation'}])
    run(cfg, date(2026,10,2), fixture=fixture, collect_only=True)
    state = load_json(cfg['data_dir'] / 'state.json')
    assert len(state['digests']['2026-10-02']) == 2
    assert 'Manual addition' in (cfg['vault_dir'] / '2026-10-02' / 'Summary.md').read_text()
    decide(cfg, paper['key'], 'discard')
    restored = add_paper(cfg, '2026-10-02', '2504.08385')
    assert restored['restored'] and not restored['already_added']
    assert paper['key'] in [p['key'] for p in day_data(cfg, '2026-10-02')['papers']]


def test_explicit_readd_supersedes_stale_discard_but_can_be_discarded_again(cfg, monkeypatch):
    from copy import deepcopy
    from litterature_assistant.state import load_state, save_state
    from litterature_assistant.review import purge_discarded
    import litterature_assistant.arxiv as arxiv
    initial, key = seed(cfg, pdf=False)
    paper = initial['papers'][key]['paper']
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda link: paper)
    path = cfg['data_dir'] / 'state.json'
    decide(cfg, key, 'discard')
    discarded = load_state(path)
    assert add_paper(cfg, '2026-10-16', paper['arxiv'])['restored']
    for stale in (initial, discarded):
        save_state(path, deepcopy(stale))
        current = load_state(path)
        assert current['papers'][key]['status'] == 'queued'
        assert key in current['digests']['2026-10-16']
        purge_discarded(cfg, deepcopy(stale))
        daily_notes(cfg, deepcopy(stale))
        assert key in [p['key'] for p in day_data(cfg, '2026-10-16')['papers']]
    restored = load_state(path)
    restored['papers'][key]['preview'] = {'priority': 'high', 'blurb': 'New preview'}
    save_state(path, restored)
    assert load_state(path)['papers'][key]['preview']['blurb'] == 'New preview'
    decide(cfg, key, 'discard')
    save_state(path, restored)
    assert load_state(path)['papers'][key]['status'] == 'discarded'
    assert add_paper(cfg, '2026-10-16', paper['arxiv'])['restored']
    assert load_state(path)['papers'][key]['status'] == 'queued'


def test_arxiv_metadata_matches_requested_entry(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    feed = '''<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2504.08385v1</id><title>Terrain\nNavigation</title><summary>An abstract.</summary><author><name>A Researcher</name></author></entry></feed>'''
    client = httpx.Client
    monkeypatch.setattr(arxiv.time, 'sleep', lambda _: None)
    monkeypatch.setattr(arxiv.httpx, 'Client', lambda **kw: client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, content=feed)), **kw))
    paper = fetch_metadata('2504.08385')
    assert paper['title'] == 'Terrain Navigation' and paper['authors'] == 'A Researcher'
    with pytest.raises(PipelineError, match='different paper'):
        fetch_metadata('2504.00001')
    with pytest.raises(PipelineError, match='different revision'):
        fetch_metadata('2504.08385v2')


def test_rating_exact_endpoint_and_no_html_false_success(cfg, monkeypatch):
    import scholarinboxcli.api.client as upstream
    requests = []
    class Client:
        def __init__(self, **kwargs): self.client = self
        def session_info(self): return {'is_logged_in': True}
        def post(self, url, json):
            requests.append((url, json))
            return httpx.Response(200, json={'success': True})
        def close(self): pass
    monkeypatch.setattr(upstream, 'ScholarInboxClient', Client)
    rate_paper(cfg, {'scholar_id': '123'}, -1)
    assert requests == [('/api/make_rating/', {'rating': -1, 'id': '123'})]
    Client.post = lambda *args, **kwargs: httpx.Response(200, text='<html>Login</html>')
    with pytest.raises(PipelineError, match='login page'):
        rate_paper(cfg, {'scholar_id': '123'}, 1)
    with pytest.raises(PipelineError, match='no verified'):
        rate_paper(cfg, {}, 1)


def test_markdown_source_navigation_assets_and_xss(cfg):
    state, key = seed(cfg)
    html = render_markdown(cfg, state, '2026-10-01', '<script>alert(1)</script>\n\n[paper](A%20terrain%20paper.md)\n\n'
        + '[PDF](<' + (cfg['data_dir'] / 'papers' / key / 'paper.pdf').as_uri() + '>)\n\n'
        + '[private](file:///etc/passwd)\n\n![tracker](https://tracker.test/x.png)\n\n[bad](javascript:alert(1))')
    assert '<script>' not in html and 'src="https://tracker' not in html
    assert 'href="file:' not in html and 'href="javascript:' not in html
    assert f'href="#day=2026-10-01&amp;paper={key}"' in html
    assert f'href="/assets/{key}/paper.pdf"' in html
    path = cfg['vault_dir'] / '2026-10-01' / 'Summary.md'
    path.write_text(path.read_text() + '\nMy own daily annotation.')
    assert 'My own daily annotation' in day_data(cfg, '2026-10-01')['summary']
    assert '&lt;!-- litterature-assistant' not in day_data(cfg, '2026-10-01')['summary']


@pytest.mark.parametrize('host', ['127.0.0.1', '0.0.0.0'])
def test_http_origin_token_and_asset_boundaries(cfg, host):
    state, key = seed(cfg)
    with ReviewServer(cfg, 0, host=host) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin) as client:
                assert client.get('/').status_code == 200
                assert client.get('/api/day?day=2026-10-01').json()['papers'][0]['key'] == key
                assert client.get('/api/days', headers={'Host': 'attacker.test'}).status_code == 403
                assert client.get('/api/days', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
                assert client.get('/assets/' + key + '/../../state.json').status_code == 404
                assert client.post('/api/review', json={'key':key,'action':'discard'}).status_code == 403
                headers={'Origin':server.origin,'X-Review-Token':server.token}
                link = {'key': key, 'link': '2504.08385v2'}
                assert client.post('/api/paper/link', json=link).status_code == 403
                response = client.post('/api/paper/link', json=link, headers=headers)
                assert response.status_code == 200
                assert response.json()['url'] == 'https://arxiv.org/abs/2504.08385v2'
                assert client.get(f'/assets/{key}/paper.pdf').content.startswith(b'%PDF')
                assert client.post('/api/review', json={'key':key,'action':'summary'}, headers=headers).status_code == 200
                assert client.post('/api/review', json={'key':key,'action':'discard'}, headers={**headers, 'Origin':'https://attacker.test'}).status_code == 403
                response=client.post('/api/review', json={'key':key,'action':'discard'}, headers=headers)
                assert response.json()['review'] == 'discarded'
                assert client.get(f'/assets/{key}/paper.pdf').status_code == 404
        finally:
            server.shutdown()
            thread.join()


def test_feedback_resolves_only_exact_arxiv_match(cfg, monkeypatch):
    import scholarinboxcli.api.client as upstream
    posted = []
    matches = [{'paper_id': 900, 'arxiv_id': '2504.08385', 'title': 'Exact result'}]
    class Client:
        def __init__(self, **kwargs): self.client = self
        def session_info(self): return {'is_logged_in': True}
        def post(self, url, json):
            if url == '/api/search': return httpx.Response(200, json={'digest_df': matches})
            posted.append(json)
            return httpx.Response(200, json={'success': True})
        def close(self): pass
    monkeypatch.setattr(upstream, 'ScholarInboxClient', Client)
    paper = {'arxiv': '2504.08385'}
    rate_paper(cfg, paper, 1)
    assert paper['scholar_id'] == '900' and posted == [{'rating': 1, 'id': '900'}]
    matches[0]['arxiv_id'] = '2504.00001'
    with pytest.raises(PipelineError, match='No unique'):
        rate_paper(cfg, {'arxiv': '2504.08385'}, 1)
    assert len(posted) == 1


def test_feedback_uses_original_digest_for_legacy_records(cfg, monkeypatch):
    import scholarinboxcli.api.client as upstream
    calls = []
    class Client:
        def __init__(self, **kwargs): self.client = self
        def session_info(self): return {'is_logged_in': True}
        def get_digest(self, day):
            calls.append(day)
            return [{'paper_id': 900, 'arxiv_id': '2504.08385', 'title': 'Known paper'}]
        def post(self, url, json):
            calls.append((url, json))
            return httpx.Response(200, json={'success': True})
        def close(self): pass
    monkeypatch.setattr(upstream, 'ScholarInboxClient', Client)
    paper = {'arxiv': '2504.08385', 'scholar_dates': ['2026-10-01']}
    rate_paper(cfg, paper, -1)
    assert calls == ['10-01-2026', ('/api/make_rating/', {'rating': -1, 'id': '900'})]


def test_launcher_reuses_same_running_app(cfg, monkeypatch):
    from litterature_assistant.web import serve
    import litterature_assistant.web as web
    seed(cfg)
    opened = []
    monkeypatch.setattr(web.webbrowser, 'open', opened.append)
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            serve(cfg, server.server_port)
            assert opened == [server.origin]
        finally:
            server.shutdown()
            thread.join()


def test_discard_survives_stale_writer_and_skips_refetch(cfg, monkeypatch):
    """Simulate a writer whose lock is not shared with the review process."""
    from litterature_assistant.state import load_state, save_state
    import litterature_assistant.pipeline as pipeline
    stale, key = seed(cfg)
    decide(cfg, key, 'discard')
    path = cfg['data_dir'] / 'state.json'
    # Even an old process using a raw JSON write cannot hide the durable decision.
    save_json(path, stale)
    assert day_data(cfg, '2026-10-02')['papers'] == []
    assert load_state(path)['papers'][key]['status'] == 'discarded'
    def unexpected(*args, **kwargs):
        pytest.fail('Discarded paper must not be downloaded or analyzed')
    monkeypatch.setattr(pipeline, 'fetch_pdf', unexpected)
    monkeypatch.setattr(pipeline, 'read_paper', unexpected)
    fixture = cfg['root'] / 'fixture.json'
    save_json(fixture, [{'paper_id': 123, 'title': 'A terrain paper', 'arxiv_id': '2504.08385'}])
    report = run(cfg, date(2026, 10, 2), fixture=fixture, reanalyze=True, agent=FakeAgent(cfg))
    assert report['agent_calls'] == report['papers_attempted'] == 0
    assert day_data(cfg, '2026-10-02')['papers'] == []
    save_state(path, stale)
    assert stale['papers'][key]['status'] == 'discarded'
    assert load_json(path)['papers'][key]['status'] == 'discarded'


def test_discard_during_analysis_wins_over_finished_result(cfg, monkeypatch):
    from litterature_assistant.state import save_state
    import litterature_assistant.pipeline as pipeline
    import copy
    state, key = seed(cfg)
    original = pipeline.read_paper
    def discard_while_reading(*args, **kwargs):
        result = original(*args, **kwargs)
        concurrent = copy.deepcopy(state)
        concurrent['papers'][key] = {'paper': {'key': key, 'scholar_id': '123'},
                                     'status': 'discarded', 'review': 'discarded'}
        save_state(cfg['data_dir'] / 'state.json', concurrent)
        return result
    monkeypatch.setattr(pipeline, 'read_paper', discard_while_reading)
    report = run(cfg, date(2026, 10, 2), collect=False, agent=FakeAgent(cfg))
    assert report['complete'] == 0 and report['discarded'] == 1
    assert day_data(cfg, '2026-10-02')['papers'] == []
    assert not (cfg['data_dir'] / 'papers' / key).exists()
    assert not (cfg['vault_dir'] / '2026-10-02' / 'A terrain paper.md').exists()

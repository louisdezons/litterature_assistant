import threading

import httpx

from litterature_assistant.core import save_json
from litterature_assistant.scholar import normalize_digest
from litterature_assistant.web import ReviewServer, search_titles
from test_personal_notes import personal
from test_pipeline import cfg
from test_review import seed


def test_title_search_spans_days_deduplicates_and_omits_unavailable(cfg):
    state, key = seed(cfg, pdf=False)
    others = normalize_digest([
        {'title': 'Terrain discarded', 'arxiv_id': '2504.00001'},
        {'title': 'Terrain outside any reading day', 'arxiv_id': '2504.00002'},
    ])
    for paper, status in zip(others, ['discarded', 'queued']):
        state['papers'][paper['key']] = {'paper': paper, 'status': status}
    state['digests']['2026-10-01'].append(others[0]['key'])
    save_json(cfg['data_dir'] / 'state.json', state)
    result = search_titles(cfg, 'TERRAIN')
    assert result['total'] == 1
    assert result['results'][0]['id'] == 'paper:' + key
    assert [s['day'] for s in result['results'][0]['sources']] == ['2026-10-02', '2026-10-01']
    assert search_titles(cfg, '  ') == {'results': [], 'total': 0}
    assert search_titles(cfg, 'nothing matching')['total'] == 0


def test_search_supports_partial_words_accents_punctuation_and_note_titles(cfg):
    path, identifier = personal(cfg, content='# Café: Terrain-Aware Robot Navigation\n\nNot a title match: invisibleword.\n')
    original = path.read_bytes()
    result = search_titles(cfg, 'CAFE nav terrain')
    assert result['total'] == 1 and result['results'][0]['id'] == 'note:' + identifier
    assert result['results'][0]['sources'][0]['note'] == identifier
    assert search_titles(cfg, 'invisibleword')['total'] == 0
    assert path.read_bytes() == original


def test_linked_personal_note_is_searchable_by_paper_or_note_title(cfg):
    state, key = seed(cfg, pdf=False)
    path, identifier = personal(cfg)
    save_json(cfg['data_dir'] / 'personal-note-links.json', {'2026-10-05': {path.name: {'paper': state['papers'][key]['paper']}}})
    for query in ('terrain', 'my research'):
        result = search_titles(cfg, query)
        assert result['total'] == 1 and result['results'][0]['id'] == 'paper:' + key
        assert any(source.get('note') == identifier for source in result['results'][0]['sources'])


def test_search_ranks_exact_title_first_and_bounds_large_results(cfg):
    personal(cfg, name='Exact.md', content='# Robot navigation\n')
    for i in range(52):
        personal(cfg, name=f'Extra {i}.md', content=f'# Advances in robot navigation {i}\n')
    result = search_titles(cfg, 'robot navigation')
    assert result['total'] == 53 and len(result['results']) == 50
    assert result['results'][0]['title'] == 'Robot navigation'


def test_http_title_search(cfg):
    _, key = seed(cfg, pdf=False)
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin, trust_env=False) as client:
                result = client.get('/api/search', params={'q': 'terrain'}).json()
                assert result['total'] == 1 and result['results'][0]['id'] == 'paper:' + key
                assert client.get('/api/search').json() == {'results': [], 'total': 0}
        finally:
            server.shutdown()
            thread.join()

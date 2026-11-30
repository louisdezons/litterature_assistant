from concurrent.futures import ThreadPoolExecutor
import threading

import httpx
import pytest

from litterature_assistant.core import PipelineError, load_json, run_lock, save_json
from litterature_assistant.favourites import favourite_data, set_favourite
from litterature_assistant.personal_notes import link_arxiv
from litterature_assistant.review import decide
from litterature_assistant.web import ReviewServer, day_data
from test_personal_notes import personal, paper
from test_pipeline import cfg
from test_review import seed


def test_persistent_shared_star_and_independent_pipeline_lock(cfg):
    state, key = seed(cfg, pdf=False)
    original = (cfg['data_dir'] / 'state.json').read_bytes()
    with run_lock(cfg['runtime_dir']):
        result = set_favourite(cfg, 'paper:' + key, True)
    assert result['favourite'] and len(result['favourites']) == 1
    set_favourite(cfg, 'paper:' + key, True)
    assert len(favourite_data(cfg)) == 1
    for day in state['digests']:
        assert day_data(cfg, day)['papers'][0]['favourite']
    assert (cfg['data_dir'] / 'state.json').read_bytes() == original
    assert not list(cfg['data_dir'].rglob('*.pdf'))
    set_favourite(cfg, 'paper:' + key, False)
    assert favourite_data(cfg) == []
    assert not day_data(cfg, '2026-10-01')['papers'][0]['favourite']


def test_personal_notes_without_link_and_shared_linked_paper(cfg, monkeypatch):
    _, key = seed(cfg, pdf=False)
    path, identifier = personal(cfg)
    original = path.read_bytes()
    set_favourite(cfg, 'note:' + identifier, True)
    assert day_data(cfg, '2026-10-05')['notes'][0]['favourite']
    monkeypatch.setattr('litterature_assistant.arxiv.fetch_metadata', lambda link: paper())
    link_arxiv(cfg, '2026-10-05', identifier, '2504.08385')
    entries = favourite_data(cfg)
    assert len(entries) == 1 and entries[0]['id'] == 'paper:' + key
    assert any(source.get('note') == identifier for source in entries[0]['sources'])
    assert day_data(cfg, '2026-10-01')['papers'][0]['favourite']
    set_favourite(cfg, 'paper:' + key, True)
    assert len(favourite_data(cfg)) == 1
    set_favourite(cfg, 'paper:' + key, False)
    assert not day_data(cfg, '2026-10-05')['notes'][0]['favourite']
    assert path.read_bytes() == original


def test_removal_of_sources_keeps_favourite_but_discard_purges_it(cfg):
    state, key = seed(cfg, pdf=False)
    set_favourite(cfg, 'paper:' + key, True)
    state['digests'] = {}
    save_json(cfg['data_dir'] / 'state.json', state)
    entry = favourite_data(cfg)[0]
    assert entry['title'] == 'A terrain paper' and entry['sources'] == []
    decide(cfg, key, 'discard')
    assert favourite_data(cfg) == []
    assert load_json(cfg['data_dir'] / 'favourites.json') == {}
    with pytest.raises(PipelineError, match='no longer available'):
        set_favourite(cfg, 'paper:' + key, True)


def test_discard_purges_note_favourited_before_linking(cfg, monkeypatch):
    _, key = seed(cfg, pdf=False)
    path, identifier = personal(cfg)
    set_favourite(cfg, 'note:' + identifier, True)
    monkeypatch.setattr('litterature_assistant.arxiv.fetch_metadata', lambda link: paper())
    link_arxiv(cfg, '2026-10-05', identifier, '2504.08385')
    decide(cfg, key, 'discard')
    assert favourite_data(cfg) == [] and path.exists()


def test_removed_note_still_listed_and_removable(cfg):
    path, identifier = personal(cfg)
    set_favourite(cfg, 'note:' + identifier, True)
    path.unlink()
    entry = favourite_data(cfg)[0]
    assert entry['title'] == 'My research' and entry['sources'] == []
    set_favourite(cfg, 'note:' + identifier, False)
    assert favourite_data(cfg) == []


def test_changing_note_link_does_not_move_existing_paper_favourite(cfg, monkeypatch):
    from litterature_assistant.scholar import normalize_digest
    path, identifier = personal(cfg)
    set_favourite(cfg, 'note:' + identifier, True)
    monkeypatch.setattr('litterature_assistant.arxiv.fetch_metadata', lambda link: paper())
    link_arxiv(cfg, '2026-10-05', identifier, '2504.08385')
    other = normalize_digest([{'title': 'Another paper', 'arxiv_id': '2504.00001'}])[0]
    monkeypatch.setattr('litterature_assistant.arxiv.fetch_metadata', lambda link: other)
    link_arxiv(cfg, '2026-10-05', identifier, other['arxiv'])
    assert [f['id'] for f in favourite_data(cfg)] == ['paper:' + paper()['key']]
    assert not day_data(cfg, '2026-10-05')['notes'][0]['favourite']


def test_concurrent_favourites_do_not_lose_updates(cfg):
    identifiers = [personal(cfg, name=f'Note {i}.md')[1] for i in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda identifier: set_favourite(cfg, 'note:' + identifier, True), identifiers))
    assert len(favourite_data(cfg)) == 8


@pytest.mark.parametrize('identifier,value', [('paper:../../config.toml', True), ([], True),
    ('paper:' + 'a' * 20, 'true'), ('paper:' + 'a' * 20, 1)])
def test_invalid_favourite_requests(cfg, identifier, value):
    with pytest.raises(PipelineError):
        set_favourite(cfg, identifier, value)
    assert not (cfg['data_dir'] / 'favourites.json').exists()


def test_http_favourites_persist_across_server_restart_and_require_token(cfg):
    _, key = seed(cfg, pdf=False)
    for first in (True, False):
        with ReviewServer(cfg, 0) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with httpx.Client(base_url=server.origin) as client:
                    payload = {'id': 'paper:' + key, 'favourite': True}
                    if first:
                        assert client.get('/api/favourites').json()['favourites'] == []
                        assert client.post('/api/favourite', json=payload).status_code == 403
                        headers = {'Origin': server.origin, 'X-Review-Token': server.token}
                        assert client.post('/api/favourite', json=payload, headers=headers).status_code == 200
                    entries = client.get('/api/favourites').json()['favourites']
                    assert len(entries) == 1 and entries[0]['id'] == 'paper:' + key
                    assert client.get('/api/day?day=2026-10-02').json()['papers'][0]['favourite']
            finally:
                server.shutdown()
                thread.join()

from concurrent.futures import ThreadPoolExecutor
import re
import threading
from urllib.parse import unquote

import httpx
import pytest

from litterature_assistant.core import PipelineError, load_json, run_lock
from litterature_assistant.libraries import create_library, library_data, move_library_paper, set_libraries
from litterature_assistant.notes import daily_notes
from litterature_assistant.personal_notes import link_arxiv
from litterature_assistant.review import decide
from litterature_assistant.scholar import normalize_digest
from litterature_assistant.web import ReviewServer
from test_personal_notes import personal, paper
from test_pipeline import cfg
from test_review import seed


def test_multiple_categories_persist_with_relative_obsidian_links(cfg):
    state, key = seed(cfg, pdf=False)
    original = (cfg['data_dir'] / 'state.json').read_bytes()
    first = create_library(cfg, 'Navigation')['id']
    second = create_library(cfg, 'Terrain & sensing')['id']
    with run_lock(cfg['runtime_dir']):
        set_libraries(cfg, 'paper:' + key, [first, second])
    set_libraries(cfg, 'paper:' + key, [first, second])
    libraries = library_data(cfg)['libraries']
    assert [len(l['papers']) for l in libraries] == [1, 1]
    assert all(l['papers'][0]['id'] == 'paper:' + key for l in libraries)
    text = (cfg['vault_dir'] / 'Libraries.md').read_text()
    assert '## Navigation' in text and '## Terrain &amp; sensing' in text
    assert '2026-10-02/A%20terrain%20paper.md' in text
    for target in re.findall(r'\]\(([^)]+)\)', text):
        assert (cfg['vault_dir'] / unquote(target)).is_file()
    assert (cfg['data_dir'] / 'state.json').read_bytes() == original
    assert not list(cfg['data_dir'].rglob('*.pdf'))
    set_libraries(cfg, 'paper:' + key, [second])
    assert [len(l['papers']) for l in library_data(cfg)['libraries']] == [0, 1]
    daily_notes(cfg, state)
    assert [len(l['papers']) for l in library_data(cfg)['libraries']] == [0, 1]


def test_unclassified_includes_only_unique_active_digest_papers(cfg):
    from litterature_assistant.core import save_json
    state, key = seed(cfg, pdf=False)
    orphan = normalize_digest([{'title': 'Cached only', 'paper_id': 999}])[0]
    state['papers'][orphan['key']] = {'paper': orphan, 'status': 'queued'}
    save_json(cfg['data_dir'] / 'state.json', state)
    personal(cfg)
    items = library_data(cfg)['unclassified']
    assert [p['id'] for p in items] == ['paper:' + key]
    assert [s['day'] for s in items[0]['sources']] == ['2026-10-02', '2026-10-01']
    category = create_library(cfg, 'Navigation')['id']
    child = create_library(cfg, 'Terrain', category)['id']
    assert set_libraries(cfg, 'paper:' + key, [child])['unclassified'] == []
    assert library_data(cfg)['unclassified'] == []
    assert len(set_libraries(cfg, 'paper:' + key, [])['unclassified']) == 1
    decide(cfg, key, 'discard')
    assert library_data(cfg)['unclassified'] == []


@pytest.mark.parametrize('name', ['', '   ', 'a' * 81, 'one\ntwo', 'bad\x00name', [], None])
def test_invalid_names(cfg, name):
    with pytest.raises(PipelineError):
        create_library(cfg, name)


def test_duplicate_names_and_safe_markdown(cfg):
    create_library(cfg, '  Café   Robots  ')
    with pytest.raises(PipelineError, match='already exists'):
        create_library(cfg, 'CAFE\u0301 ROBOTS')
    create_library(cfg, '[Example](javascript:bad) <!-- litterature-assistant:end -->')
    text = (cfg['vault_dir'] / 'Libraries.md').read_text()
    assert '\\[Example\\]\\(javascript:bad\\)' in text
    assert text.count('<!-- litterature-assistant:end -->') == 1


def test_preserves_personal_index_text_and_does_not_rewrite_on_refresh(cfg):
    cfg['vault_dir'].mkdir()
    path = cfg['vault_dir'] / 'Libraries.md'
    path.write_text('My library introduction.\n')
    create_library(cfg, 'Navigation')
    path.write_text(path.read_text() + '\nMy own annotations.\n')
    library_data(cfg)
    before = path.stat().st_mtime_ns
    library_data(cfg)
    assert path.stat().st_mtime_ns == before
    assert path.read_text().startswith('My library introduction.')
    assert path.read_text().endswith('My own annotations.\n')


def test_index_failure_does_not_commit_category(cfg):
    library_data(cfg)
    path = cfg['vault_dir'] / 'Libraries.md'
    path.write_text('<!-- litterature-assistant:start -->\nBroken block\n')
    with pytest.raises(PipelineError, match='Malformed'):
        create_library(cfg, 'Navigation')
    assert load_json(cfg['data_dir'] / 'libraries.json') == {}
    assert path.read_text().endswith('Broken block\n')


def test_link_promotion_and_discard_keep_membership_consistent(cfg, monkeypatch):
    _, key = seed(cfg, pdf=False)
    path, identifier = personal(cfg)
    original = path.read_bytes()
    category = create_library(cfg, 'Navigation')['id']
    set_libraries(cfg, 'note:' + identifier, [category])
    monkeypatch.setattr('litterature_assistant.arxiv.fetch_metadata', lambda link: paper())
    link_arxiv(cfg, '2026-10-05', identifier, '2504.08385')
    items = library_data(cfg)['libraries'][0]['papers']
    assert len(items) == 1 and items[0]['id'] == 'paper:' + key
    assert len(items[0]['paths']) == 3
    assert path.read_bytes() == original
    decide(cfg, key, 'discard')
    assert library_data(cfg)['libraries'][0]['papers'] == []
    assert 'A terrain paper' not in (cfg['vault_dir'] / 'Libraries.md').read_text()


def test_relink_does_not_move_existing_paper_membership(cfg, monkeypatch):
    path, identifier = personal(cfg)
    category = create_library(cfg, 'Navigation')['id']
    set_libraries(cfg, 'note:' + identifier, [category])
    monkeypatch.setattr('litterature_assistant.arxiv.fetch_metadata', lambda link: paper())
    link_arxiv(cfg, '2026-10-05', identifier, '2504.08385')
    other = normalize_digest([{'title': 'Other paper', 'arxiv_id': '2504.00001'}])[0]
    monkeypatch.setattr('litterature_assistant.arxiv.fetch_metadata', lambda link: other)
    link_arxiv(cfg, '2026-10-05', identifier, other['arxiv'])
    items = library_data(cfg)['libraries'][0]['papers']
    assert items[0]['id'] == 'paper:' + paper()['key'] and items[0]['paths'] == []


def test_missing_note_retained_without_broken_links_and_removable(cfg):
    path, identifier = personal(cfg, name='Paper [1] #2.md')
    category = create_library(cfg, 'Reading')['id']
    set_libraries(cfg, 'note:' + identifier, [category])
    assert 'Paper%20%5B1%5D%20%232.md' in (cfg['vault_dir'] / 'Libraries.md').read_text()
    path.unlink()
    assert library_data(cfg)['libraries'][0]['papers'][0]['paths'] == []
    assert 'note unavailable' in (cfg['vault_dir'] / 'Libraries.md').read_text()
    set_libraries(cfg, 'note:' + identifier, [])
    assert library_data(cfg)['libraries'][0]['papers'] == []


def test_concurrent_memberships_and_validation(cfg):
    identifiers = [personal(cfg, name=f'Note {i}.md')[1] for i in range(8)]
    category = create_library(cfg, 'Reading')['id']
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda key: set_libraries(cfg, 'note:' + key, [category]), identifiers))
    assert len(library_data(cfg)['libraries'][0]['papers']) == 8
    for identifier, categories in [('paper:../bad', []), ([], []), ('note:' + identifiers[0], [category, 'missing']),
                                   ('note:' + identifiers[0], [None]), ('note:' + identifiers[0], 'bad')]:
        with pytest.raises(PipelineError):
            set_libraries(cfg, identifier, categories)
    assert len(library_data(cfg)['libraries'][0]['papers']) == 8


def test_http_libraries_require_token_and_survive_restart(cfg):
    _, key = seed(cfg, pdf=False)
    for first in (True, False):
        with ReviewServer(cfg, 0) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with httpx.Client(base_url=server.origin, trust_env=False) as client:
                    headers = {'Origin': server.origin, 'X-Review-Token': server.token}
                    if first:
                        assert client.post('/api/library', json={'name': 'Navigation'}).status_code == 403
                        result = client.post('/api/library', json={'name': 'Navigation'}, headers=headers)
                        assert result.status_code == 200
                        payload = {'id': 'paper:' + key, 'libraries': [result.json()['id']]}
                        assert client.post('/api/libraries/set', json=payload).status_code == 403
                        assert client.post('/api/libraries/set', json=payload, headers=headers).status_code == 200
                    result = client.get('/api/libraries').json()['libraries']
                    assert result[0]['name'] == 'Navigation' and result[0]['papers'][0]['id'] == 'paper:' + key
            finally:
                server.shutdown()
                thread.join()


def test_nested_libraries_persist_with_sibling_names_and_nested_index(cfg):
    _, key = seed(cfg, pdf=False)
    parent = create_library(cfg, 'Navigation')['id']
    child = create_library(cfg, 'Terrain', parent)['id']
    grandchild = create_library(cfg, 'Outdoor', child)['id']
    create_library(cfg, 'Terrain')  # Same name allowed under a different parent.
    with pytest.raises(PipelineError, match='already exists'):
        create_library(cfg, 'TERRAIN', parent)
    for invalid in ('missing', [], 7):
        with pytest.raises(PipelineError, match='parent'):
            create_library(cfg, 'Bad parent', invalid)
    set_libraries(cfg, 'paper:' + key, [grandchild])
    libraries = {l['id']: l for l in library_data(cfg)['libraries']}
    assert libraries[parent]['parent_id'] is None
    assert libraries[child]['parent_id'] == parent
    assert libraries[grandchild]['parent_id'] == child
    text = (cfg['vault_dir'] / 'Libraries.md').read_text()
    assert text.index('## Navigation') < text.index('### Terrain') < text.index('#### Outdoor')
    assert '2026-10-02/A%20terrain%20paper.md' in text


def test_move_to_sublibrary_and_back_preserves_other_memberships_and_no_duplicates(cfg):
    _, key = seed(cfg, pdf=False)
    identifier = 'paper:' + key
    parent = create_library(cfg, 'Navigation')['id']
    child = create_library(cfg, 'Terrain', parent)['id']
    other = create_library(cfg, 'Other')['id']
    set_libraries(cfg, identifier, [parent, other])
    original = load_json(cfg['data_dir'] / 'libraries.json')[parent]['members'][identifier]
    for _ in range(2):  # Retry a completed move safely.
        move_library_paper(cfg, identifier, parent, child)
    saved = load_json(cfg['data_dir'] / 'libraries.json')
    assert saved[parent]['members'] == {}
    assert saved[child]['members'] == {identifier: original}
    assert identifier in saved[other]['members']
    # Moving to a library that already contains the paper must not duplicate it.
    set_libraries(cfg, identifier, [parent, child, other])
    move_library_paper(cfg, identifier, child, parent)
    saved = load_json(cfg['data_dir'] / 'libraries.json')
    assert saved[child]['members'] == {}
    assert list(saved[parent]['members']) == [identifier]
    assert identifier in saved[other]['members']
    move_library_paper(cfg, identifier, parent, parent)
    assert load_json(cfg['data_dir'] / 'libraries.json') == saved


def test_invalid_or_failed_move_leaves_memberships_unchanged(cfg):
    _, key = seed(cfg, pdf=False)
    parent = create_library(cfg, 'Navigation')['id']
    child = create_library(cfg, 'Terrain', parent)['id']
    set_libraries(cfg, 'paper:' + key, [parent])
    path = cfg['data_dir'] / 'libraries.json'
    original = path.read_bytes()
    for identifier, source, target in [('paper:' + key, parent, 'missing'),
                                       ('paper:' + '0' * 20, parent, child),
                                       ([], parent, child), ('paper:' + key, [], child)]:
        with pytest.raises(PipelineError):
            move_library_paper(cfg, identifier, source, target)
        assert path.read_bytes() == original
    (cfg['vault_dir'] / 'Libraries.md').write_text('<!-- litterature-assistant:start -->\nBroken block\n')
    with pytest.raises(PipelineError, match='Malformed'):
        move_library_paper(cfg, 'paper:' + key, parent, child)
    assert path.read_bytes() == original


def test_http_sublibrary_and_move_require_token_and_survive_restart(cfg):
    _, key = seed(cfg, pdf=False)
    parent = create_library(cfg, 'Navigation')['id']
    set_libraries(cfg, 'paper:' + key, [parent])
    child = None
    for first in (True, False):
        with ReviewServer(cfg, 0) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with httpx.Client(base_url=server.origin, trust_env=False) as client:
                    headers = {'Origin': server.origin, 'X-Review-Token': server.token}
                    if first:
                        result = client.post('/api/library', json={'name': 'Terrain', 'parent_id': parent}, headers=headers)
                        assert result.status_code == 200
                        child = result.json()['id']
                        payload = {'id': 'paper:' + key, 'source_id': parent, 'target_id': child}
                        assert client.post('/api/libraries/move', json=payload).status_code == 403
                        assert client.post('/api/libraries/move', json=payload, headers=headers).status_code == 200
                    libraries = {l['id']: l for l in client.get('/api/libraries').json()['libraries']}
                    assert libraries[parent]['papers'] == []
                    assert libraries[child]['parent_id'] == parent
                    assert libraries[child]['papers'][0]['id'] == 'paper:' + key
                    assert client.get('/api/days').json()['counts']['2026-10-02']['unread'] == 0
            finally:
                server.shutdown()
                thread.join()

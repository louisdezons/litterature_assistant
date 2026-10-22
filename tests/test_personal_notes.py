from pathlib import Path
import threading

import httpx
import pytest

from litterature_assistant.core import PipelineError, START, END, load_json, run_lock, save_json
from litterature_assistant.notes import daily_notes
from litterature_assistant.personal_notes import (PERSONAL_START, discover_notes, download_pdf,
    find_note, link_arxiv, note_id, sync_personal_digests)
from litterature_assistant.review import decide, library_pdf
from litterature_assistant.scholar import normalize_digest
from litterature_assistant.web import ReviewServer, day_data, note_data, reading_days
from test_pipeline import cfg, make_pdf


def personal(cfg, day='2026-10-05', name='My note.md', content='# My research\n\nOriginal handwritten ideas.\n'):
    path = cfg['vault_dir'] / day / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path, note_id(day, name)


def paper():
    return normalize_digest([{'title': 'Linked research paper', 'arxiv_id': '2504.08385'}])[0]


def test_discovery_preserves_sources_and_excludes_managed_notes(cfg):
    path, identifier = personal(cfg, name='R&D #1.MD', content='---\ntitle: Hidden metadata\n---\n# User title\n\nFirst idea.\n\nSecond idea.\n')
    original = path.read_bytes()
    (path.parent / 'Generated.md').write_text(START+'\nGenerated\n'+END)
    (path.parent / 'Known.md').write_text('Known managed paper')
    (path.parent / '.hidden.md').write_text('Private scratch')
    save_json(cfg['data_dir'] / 'note-paths.json', {'2026-10-05': {'key': 'Known.md'}})
    notes = discover_notes(cfg)['2026-10-05']
    assert [n['id'] for n in notes] == [identifier]
    assert notes[0]['title'] == 'User title' and notes[0]['excerpt'] == 'First idea. Second idea.'
    assert path.read_bytes() == original
    sync_personal_digests(cfg)
    html = day_data(cfg, '2026-10-05')['summary']
    assert f'href="#day=2026-10-05&amp;note={identifier}"' in html
    assert 'Hidden metadata' not in html and '&lt;!--' not in html


def test_user_only_weekend_appears_without_restoring_weekend_digest(cfg):
    path, identifier = personal(cfg, day='2026-09-27')
    original = path.read_bytes()
    state = {'papers': {}, 'digests': {}}
    save_json(cfg['data_dir'] / 'state.json', state)
    daily_notes(cfg, state)
    assert reading_days(cfg) == ['2026-09-27']
    data = day_data(cfg, '2026-09-27')
    assert data['notes'][0]['id'] == identifier and not data['can_analyze'] and data['papers'] == []
    assert load_json(cfg['data_dir'] / 'state.json')['digests'] == {}
    assert path.read_bytes() == original


def test_summary_updates_on_edit_rename_removal_and_preserves_user_text(cfg):
    path, identifier = personal(cfg)
    reading_days(cfg)
    summary = path.parent / 'Summary.md'
    summary.write_text('Daily journal.\n' + summary.read_text() + '\nClosing thoughts.\n')
    path.write_text('### Abstract\nNew handwritten idea.\n')
    reading_days(cfg)
    once = summary.read_bytes()
    reading_days(cfg)
    assert summary.read_bytes() == once
    assert 'New handwritten idea.' in summary.read_text() and 'Original handwritten' not in summary.read_text()
    assert 'Daily journal.' in summary.read_text() and 'Closing thoughts.' in summary.read_text()
    path.rename(path.with_name('Renamed.md'))
    reading_days(cfg)
    assert 'Renamed.md' in summary.read_text() and 'My%20note.md' not in summary.read_text()
    with pytest.raises(PipelineError):
        find_note(cfg, '2026-10-05', identifier)
    path.with_name('Renamed.md').unlink()
    assert reading_days(cfg) == []
    assert 'Independent notes' not in summary.read_text() and 'Daily journal.' in summary.read_text()


def test_linking_is_explicit_download_optional_and_source_unchanged(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    import litterature_assistant.documents as documents
    path, identifier = personal(cfg)
    original = path.read_bytes()
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda link: paper())
    def no_download(*args):
        pytest.fail('Linking alone must not download a PDF')
    monkeypatch.setattr(documents, 'fetch_pdf', no_download)
    result = link_arxiv(cfg, '2026-10-05', identifier, '2504.08385')
    assert result['note']['paper']['arxiv'] == '2504.08385' and not result['note']['saved']
    assert not (cfg['data_dir'] / 'state.json').exists()  # No automatic analysis queue entry.
    assert path.read_bytes() == original
    assert 'Linked research paper' in (path.parent / 'Summary.md').read_text()
    assert 'My research' in note_data(cfg, '2026-10-05', identifier)['html']


def test_link_download_and_later_download_reuse_existing_pdf(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    import litterature_assistant.documents as documents
    path, identifier = personal(cfg)
    original = path.read_bytes()
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda link: paper())
    calls = []
    def download(url, target, config):
        calls.append(url)
        make_pdf(target)
    monkeypatch.setattr(documents, 'fetch_pdf', download)
    linked = link_arxiv(cfg, '2026-10-05', identifier, '2504.08385', True)
    assert linked['note']['saved'] and library_pdf(cfg, paper()['key']).exists()
    download_pdf(cfg, '2026-10-05', identifier)
    link_arxiv(cfg, '2026-10-05', identifier, '2504.08385', True)
    assert calls == ['https://arxiv.org/pdf/2504.08385'] and path.read_bytes() == original


def test_failed_pdf_keeps_link_for_retry(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    import litterature_assistant.documents as documents
    path, identifier = personal(cfg)
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda link: paper())
    def fail(*args):
        raise PipelineError('PDF service unavailable')
    monkeypatch.setattr(documents, 'fetch_pdf', fail)
    result = link_arxiv(cfg, '2026-10-05', identifier, '2504.08385', True)
    assert result['warning'] == 'PDF service unavailable' and result['note']['paper'] and not result['note']['saved']
    assert find_note(cfg, '2026-10-05', identifier)['paper']['key'] == paper()['key']


def test_shared_paper_discard_removes_association_not_personal_note(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    path, identifier = personal(cfg)
    original = path.read_bytes()
    p = paper()
    save_json(cfg['data_dir'] / 'state.json', {'papers': {p['key']: {'paper': p, 'status': 'queued'}}, 'digests': {'2026-10-05': [p['key']]}})
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda link: p)
    link_arxiv(cfg, '2026-10-05', identifier, p['arxiv'])
    make_pdf(library_pdf(cfg, p['key']))
    decide(cfg, p['key'], 'discard')
    assert path.read_bytes() == original and not library_pdf(cfg, p['key']).exists()
    assert find_note(cfg, '2026-10-05', identifier)['paper'] is None
    link_arxiv(cfg, '2026-10-05', identifier, p['arxiv'])
    assert find_note(cfg, '2026-10-05', identifier)['paper']['key'] == p['key']
    assert path.read_bytes() == original


def test_skips_symlinks_and_nested_files(cfg, tmp_path):
    path, identifier = personal(cfg)
    outside = tmp_path / 'private.md'
    outside.write_text('Must not serve this file')
    (path.parent / 'link.md').symlink_to(outside)
    (path.parent / 'nested').mkdir()
    (path.parent / 'nested' / 'nested.md').write_text('Nested')
    (cfg['vault_dir'] / '2026-10-04').symlink_to(path.parent, target_is_directory=True)
    notes = discover_notes(cfg)
    assert len(notes['2026-10-05']) == 1 and '2026-10-04' not in notes
    for day, key in [('../2026-10-05', identifier), ('2026-10-05', '../private.md'), ('2026-10-05', note_id('2026-10-05','link.md'))]:
        with pytest.raises(PipelineError):
            find_note(cfg, day, key)


def test_link_revalidates_removed_note_after_metadata_lookup(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    path, identifier = personal(cfg)
    def lookup(link):
        path.unlink()
        return paper()
    monkeypatch.setattr(arxiv, 'fetch_metadata', lookup)
    with pytest.raises(PipelineError, match='moved or removed'):
        link_arxiv(cfg, '2026-10-05', identifier, '2504.08385', True)
    assert not (cfg['data_dir'] / 'personal-note-links.json').exists()


def test_suggests_existing_arxiv_link_without_fetching(cfg):
    path, _ = personal(cfg, content='My notes on [this paper](https://arxiv.org/abs/2504.08385).')
    n = discover_notes(cfg)['2026-10-05'][0]
    assert n['suggested_arxiv'] == 'https://arxiv.org/abs/2504.08385' and n['paper'] is None
    path.write_text(path.read_text() + '\nhttps://arxiv.org/abs/2504.00001')
    assert discover_notes(cfg)['2026-10-05'][0]['suggested_arxiv'] == ''


def test_new_paper_on_personal_only_day_has_one_summary_heading(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    path, identifier = personal(cfg, day='2026-09-27')
    sync_personal_digests(cfg)
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda link: paper())
    arxiv.add_paper(cfg, '2026-09-27', '2504.08385')
    summary = (path.parent / 'Summary.md').read_text()
    assert summary.count('# Daily reading —') == 1 and summary.count(PERSONAL_START) == 1
    assert 'My research' in summary


def test_http_personal_note_link_download_and_private_paths(cfg, monkeypatch):
    import litterature_assistant.arxiv as arxiv
    import litterature_assistant.documents as documents
    path, identifier = personal(cfg)
    original = path.read_bytes()
    monkeypatch.setattr(arxiv, 'fetch_metadata', lambda link: paper())
    monkeypatch.setattr(documents, 'fetch_pdf', lambda url, target, cfg: make_pdf(target))
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin) as client:
                assert client.get('/api/days').json()['days'] == ['2026-10-05']
                assert 'Original handwritten ideas.' in client.get(f'/api/note?day=2026-10-05&id={identifier}').json()['html']
                payload = {'day': '2026-10-05', 'id': identifier, 'link': '2504.08385'}
                assert client.post('/api/note/link', json=payload).status_code == 403
                headers = {'Origin': server.origin, 'X-Review-Token': server.token}
                assert client.post('/api/note/link', json=payload, headers=headers).json()['note']['paper']
                assert client.post('/api/note/download', json=payload, headers=headers).json()['note']['saved']
                assert client.get(f'/note-assets/2026-10-05/{identifier}/paper.pdf').content.startswith(b'%PDF-')
                assert client.get('/api/note?day=2026-10-05&id=../../config.toml').status_code == 404
                path.unlink()
                assert client.get(f'/note-assets/2026-10-05/{identifier}/paper.pdf').status_code == 404
        finally:
            server.shutdown()
            thread.join()

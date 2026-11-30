import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from litterature_assistant.core import PipelineError, load_json, run_lock, save_json
from litterature_assistant.libraries import create_library, set_libraries
from litterature_assistant.review import library_pdf
from litterature_assistant.web import ReviewServer, empty_past_days, reading_day_counts, reading_days, remove_empty_days
from test_personal_notes import personal
from test_pipeline import cfg, make_pdf
from test_review import seed


def test_unread_tracks_library_membership_across_all_days(cfg):
    state, key = seed(cfg, pdf=False)
    days = reading_days(cfg)
    assert reading_day_counts(cfg, days) == {day: {'papers': 1, 'unread': 1} for day in days}
    # Keeping only generated summary text does not save the PDF or categorize it.
    state['papers'][key]['review'] = 'summary_only'
    save_json(cfg['data_dir'] / 'state.json', state)
    assert reading_day_counts(cfg, days)[days[0]]['unread'] == 1
    library = create_library(cfg, 'Navigation')['id']
    set_libraries(cfg, 'paper:' + key, [library])
    assert reading_day_counts(cfg, days) == {day: {'papers': 1, 'unread': 0} for day in days}
    set_libraries(cfg, 'paper:' + key, [])
    assert reading_day_counts(cfg, days)[days[0]]['unread'] == 1


@pytest.mark.parametrize('legacy', [False, True])
def test_saved_pdf_excludes_paper_from_unread_without_review_flag(cfg, legacy):
    _, key = seed(cfg, pdf=False)
    path = cfg['data_dir'] / 'papers' / key / 'paper.pdf' if legacy else library_pdf(cfg, key)
    make_pdf(path)
    assert reading_day_counts(cfg, ['2026-10-01']) == {'2026-10-01': {'papers': 1, 'unread': 0}}


def test_counts_deduplicate_linked_papers_and_exclude_standalone_notes_and_discarded(cfg):
    state, key = seed(cfg, pdf=False)
    path, identifier = personal(cfg, day='2026-10-01')
    personal(cfg, day='2026-10-03')
    library = create_library(cfg, 'Navigation')['id']
    set_libraries(cfg, 'note:' + identifier, [library])
    save_json(cfg['data_dir'] / 'personal-note-links.json', {
        '2026-10-01': {path.name: {'paper': state['papers'][key]['paper']}}})
    days = reading_days(cfg)
    assert reading_day_counts(cfg, days) == {
        '2026-10-01': {'papers': 1, 'unread': 0},
        '2026-10-02': {'papers': 1, 'unread': 0},
        '2026-10-03': {'papers': 0, 'unread': 0},
    }
    state['papers'][key]['status'] = 'discarded'
    save_json(cfg['data_dir'] / 'state.json', state)
    assert all(count == {'papers': 0, 'unread': 0} for count in reading_day_counts(cfg, days).values())


def test_days_endpoint_includes_counts(cfg):
    seed(cfg, pdf=False)
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin, trust_env=False) as client:
                response = client.get('/api/days')
                assert response.status_code == 200
                data = response.json()
                assert data['days'] == ['2026-10-02', '2026-10-01']
                assert data['counts'] == {day: {'papers': 1, 'unread': 1} for day in data['days']}
        finally:
            server.shutdown()
            thread.join()


def test_remove_empty_days_preserves_data_and_restores_days_with_new_content(cfg):
    state, key = seed(cfg, pdf=False)
    state['papers'][key]['status'] = 'discarded'
    save_json(cfg['data_dir'] / 'state.json', state)
    before = {p: p.read_bytes() for root in (cfg['data_dir'], cfg['vault_dir'])
              for p in root.rglob('*') if p.is_file()}
    assert remove_empty_days(cfg)['removed'] == ['2026-10-02', '2026-10-01']
    assert reading_days(cfg) == []
    assert remove_empty_days(cfg)['removed'] == []
    assert all(p.read_bytes() == content for p, content in before.items())
    personal(cfg, day='2026-10-01')
    assert reading_days(cfg) == ['2026-10-01']
    state['papers'][key]['status'] = 'queued'
    save_json(cfg['data_dir'] / 'state.json', state)
    assert reading_days(cfg) == ['2026-10-02', '2026-10-01']


def test_remove_empty_days_keeps_papers_notes_today_and_future(cfg):
    state, _ = seed(cfg, pdf=False)
    today = datetime.now(ZoneInfo(cfg['timezone'])).date()
    dates = [(today + timedelta(days=offset)).isoformat() for offset in (-4, -3, -2, 0, 1)]
    state['digests'].update({day: [] for day in dates})
    save_json(cfg['data_dir'] / 'state.json', state)
    personal(cfg, day=dates[1])
    assert empty_past_days(cfg) == {dates[0], dates[2]}
    assert set(remove_empty_days(cfg)['removed']) == {dates[0], dates[2]}
    assert set(reading_days(cfg)) == {'2026-10-01', '2026-10-02', dates[1], dates[3], dates[4]}


def test_remove_empty_days_works_during_analysis_without_modifying_papers(cfg):
    state, key = seed(cfg, pdf=False)
    state['digests']['2000-01-01'] = []
    save_json(cfg['data_dir'] / 'state.json', state)
    with run_lock(cfg['runtime_dir']):
        assert remove_empty_days(cfg) == {'removed': ['2000-01-01']}
        assert '2000-01-01' not in reading_days(cfg)
        assert load_json(cfg['data_dir'] / 'state.json') == state
        # New papers restore visibility even while analysis still holds its lock.
        state['digests']['2000-01-01'] = [key]
        save_json(cfg['data_dir'] / 'state.json', state)
        assert '2000-01-01' in reading_days(cfg)


def test_remove_empty_days_endpoint_rechecks_contents_and_requires_token(cfg):
    state, key = seed(cfg, pdf=False)
    state['digests']['2000-01-01'] = []
    save_json(cfg['data_dir'] / 'state.json', state)
    with ReviewServer(cfg, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=server.origin, trust_env=False) as client:
                assert client.get('/api/days').json()['empty_past_days'] == ['2000-01-01']
                assert client.post('/api/days/remove-empty', json={}).status_code == 403
                # A paper arriving after the bar loaded must keep its day visible.
                state['digests']['2000-01-01'] = [key]
                save_json(cfg['data_dir'] / 'state.json', state)
                headers = {'Origin': server.origin, 'X-Review-Token': server.token}
                response = client.post('/api/days/remove-empty', json={}, headers=headers)
                assert response.status_code == 200 and response.json() == {'removed': []}
                state['digests']['2000-01-01'] = []
                save_json(cfg['data_dir'] / 'state.json', state)
                with run_lock(cfg['runtime_dir']):
                    response = client.post('/api/days/remove-empty', json={}, headers=headers)
                assert response.status_code == 200 and response.json() == {'removed': ['2000-01-01']}
                assert '2000-01-01' not in client.get('/api/days').json()['days']
                assert '2000-01-01' in load_json(cfg['data_dir'] / 'state.json')['digests']
        finally:
            server.shutdown()
            thread.join()

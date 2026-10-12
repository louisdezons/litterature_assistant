import threading

import httpx
import pytest

from litterature_assistant.core import save_json
from litterature_assistant.libraries import create_library, set_libraries
from litterature_assistant.review import library_pdf
from litterature_assistant.web import ReviewServer, reading_day_counts, reading_days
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

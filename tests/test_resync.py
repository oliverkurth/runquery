"""A resync removes the activities that were deleted on Strava."""

import json
from pathlib import Path

from conftest import ACCESS_TOKEN, run_jobs
from runquery import jobs, sync
from test_jobs import Setup
from test_sync import add_activities, saved_ids
from test_sync_api import post_sync, status
from test_search_and_photos import search

import pytest


@pytest.fixture
def setup(tmp_path):
    return Setup(tmp_path / "instance")


def adir_of(setup):
    return Path(setup.adir())


def fetch_all(setup):
    setup.enqueue("older")
    setup.worker.run_all()


def test_resync_removes_deleted_activities(setup):
    strava = setup.stravas[ACCESS_TOKEN]
    add_activities(strava, 5)
    fetch_all(setup)
    adir = adir_of(setup)
    # cached photos and streams of an activity that will be deleted
    (adir / "activities" / "2" / "photos").mkdir(parents=True)
    (adir / "activities" / "4" / "streams").mkdir(parents=True)
    del strava.activities[2]
    del strava.activities[4]

    setup.enqueue("resync")
    setup.worker.run_all()
    assert saved_ids(adir) == [1, 3, 5]
    assert not (adir / "activities" / "2").exists()
    assert not (adir / "activities" / "4").exists()
    assert sync.load_state(str(adir))['resync_started'] is None


def test_old_data_stays_until_the_end(setup):
    strava = setup.stravas[ACCESS_TOKEN]
    add_activities(strava, 450)
    fetch_all(setup)
    adir = adir_of(setup)
    del strava.activities[1]
    setup.enqueue("resync")
    setup.worker.run_once()
    setup.worker.run_once()
    # 2 of 3 pages: nothing removed yet
    assert len(saved_ids(adir)) == 450
    setup.worker.run_all()
    assert saved_ids(adir) == list(range(2, 451))


def test_a_cancelled_resync_is_finished_by_load_all(setup):
    strava = setup.stravas[ACCESS_TOKEN]
    add_activities(strava, 450)
    fetch_all(setup)
    adir = adir_of(setup)
    del strava.activities[7]
    setup.enqueue("resync")
    setup.worker.run_once()
    jobs.cancel(setup.instance, 4242)
    assert len(saved_ids(adir)) == 450

    setup.enqueue("older")
    setup.worker.run_all()
    assert 7 not in saved_ids(adir)
    assert len(saved_ids(adir)) == 449


def test_load_all_without_resync_removes_nothing(setup):
    strava = setup.stravas[ACCESS_TOKEN]
    add_activities(strava, 5)
    setup.enqueue("older", count=3)
    setup.worker.run_all()
    del strava.activities[5]
    fetch_all(setup)
    # only a resync can tell what is gone
    assert saved_ids(adir_of(setup)) == [1, 2, 3, 4, 5]


def test_a_second_full_fetch_after_a_resync_removes_nothing(setup):
    strava = setup.stravas[ACCESS_TOKEN]
    add_activities(strava, 5)
    setup.enqueue("resync")
    setup.worker.run_all()
    adir = adir_of(setup)
    # an activity fetched earlier, then a resync of only the newer ones...
    s = sync.load_state(str(adir))
    assert s['reached_end'] and s['resync_started'] is None
    add_activities(strava, 2, first_id=10, start=sync.from_epoch(s['newest'] + 86400))
    setup.enqueue("newer")
    setup.worker.run_all()
    assert saved_ids(adir) == [1, 2, 3, 4, 5, 10, 11]


def test_a_state_without_resync_started(setup):
    adir = adir_of(setup)
    adir.mkdir(parents=True)
    (adir / "sync.json").write_text(json.dumps({'newest': None, 'oldest': None, 'oldest_ids': [],
                                                'reached_end': False, 'checked': 0}))
    assert sync.load_state(str(adir))['resync_started'] is None


def test_file_clock_is_not_ahead_of_files(tmp_path):
    for _ in range(50):
        since = sync.file_clock(str(tmp_path))
        f = tmp_path / "a.json"
        f.write_text("{}")
        assert f.stat().st_mtime_ns >= since
    assert not (tmp_path / "clock").exists()


def test_resync_in_the_app(logged_in, strava, athlete_dir):
    add_activities(strava, 5)
    search(logged_in)
    del strava.activities[3]
    post_sync(logged_in, {'kind': "resync"})
    assert status(logged_in)['job']['kind'] == "resync"
    run_jobs(logged_in.application)
    assert saved_ids(athlete_dir) == [1, 2, 4, 5]
    assert status(logged_in)['count'] == 4
    assert logged_in.get("/activity?id=3").status_code == 404


def test_next_tick_is_after_earlier_files_and_not_after_later_ones(tmp_path):
    for _ in range(20):
        before = tmp_path / "before.json"
        before.write_text("{}")
        since = sync.next_tick(str(tmp_path))
        after = tmp_path / "after.json"
        after.write_text("{}")
        assert before.stat().st_mtime_ns < since <= after.stat().st_mtime_ns

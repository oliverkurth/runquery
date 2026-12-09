"""Fetching the activity list in batches: runquery.sync."""

import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest

import runquery
from conftest import FakeClient, log_in, run_jobs, make_activity, save_cached_activity
from runquery import sync
from stravalib import exc


START = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)


def add_activities(strava, n, first_id=1, start=START):
    """n activities, one a day from `start`, ids in the same order"""
    for i in range(n):
        when = start + timedelta(days=i)
        strava.add_activity(id=first_id + i, start_date=when.strftime("%Y-%m-%dT%H:%M:%SZ"))


def saved_ids(athlete_dir):
    return sorted(int(p.stem) for p in (athlete_dir / "activities").glob("*.json"))


def state(athlete_dir):
    return sync.load_state(str(athlete_dir))


@pytest.fixture
def fc(strava):
    return FakeClient(strava)


@pytest.fixture
def adir(tmp_path):
    return tmp_path / "athlete"


# --- the first batch, and older ones ------------------------------------------

def test_first_refresh_fetches_newest_batch(strava, fc, adir):
    add_activities(strava, 250)
    assert sync.refresh(fc, str(adir), batch_size=100) == 100
    assert saved_ids(adir) == list(range(151, 251))
    s = state(adir)
    assert s['reached_end'] is False
    assert s['newest'] == int((START + timedelta(days=249)).timestamp())
    assert s['oldest'] == int((START + timedelta(days=150)).timestamp())
    assert s['checked'] > 0
    assert strava.calls_of("get_activities") == [("get_activities", None, None, 100)]


def test_fetch_older_continues_until_the_end(strava, fc, adir):
    add_activities(strava, 250)
    sync.refresh(fc, str(adir), batch_size=100)
    assert sync.fetch_older(fc, str(adir), 100) == 100
    assert saved_ids(adir) == list(range(51, 251))
    assert state(adir)['reached_end'] is False
    assert sync.fetch_older(fc, str(adir), 100) == 50
    assert saved_ids(adir) == list(range(1, 251))
    assert state(adir)['reached_end'] is True

    calls = len(strava.calls)
    assert sync.fetch_older(fc, str(adir), 100) == 0
    assert len(strava.calls) == calls


def test_fetch_older_all(strava, fc, adir):
    add_activities(strava, 250)
    assert sync.fetch_older(fc, str(adir), None) == 250
    assert state(adir)['reached_end'] is True


def test_batch_ending_exactly_at_the_end(strava, fc, adir):
    add_activities(strava, 100)
    sync.fetch_older(fc, str(adir), 100)
    # strava can't tell that nothing older is left: the next batch finds out
    assert state(adir)['reached_end'] is False
    assert sync.fetch_older(fc, str(adir), 100) == 0
    assert state(adir)['reached_end'] is True


def test_zero_count_fetches_nothing(strava, fc, adir):
    add_activities(strava, 5)
    assert sync.fetch_older(fc, str(adir), 0) == 0
    assert strava.calls_of("get_activities") == []


def test_cut_off_fetch_resumes(strava, fc, adir):
    add_activities(strava, 250)
    sync.fetch_older(fc, str(adir), 100)
    strava.fail_after = 30
    with pytest.raises(exc.Fault):
        sync.fetch_older(fc, str(adir), 100)
    # what arrived is kept, and the state says how far it got. The first
    # of the 30 is the oldest one of the last batch, fetched again on purpose.
    assert saved_ids(adir) == list(range(122, 251))

    strava.fail_after = None
    assert sync.fetch_older(fc, str(adir), 100) == 100
    # no gap, and the next batch starts below the cut-off
    assert saved_ids(adir) == list(range(22, 251))


def test_activities_in_the_same_second_across_batches(strava, fc, adir):
    add_activities(strava, 2, first_id=1)
    same = "2026-03-01T08:00:00Z"
    for i in (10, 11, 12):
        strava.add_activity(id=i, start_date=same)
    add_activities(strava, 1, first_id=20, start=datetime(2026, 4, 1, tzinfo=timezone.utc))

    sync.fetch_older(fc, str(adir), 2)     # id 20 and one of 10-12
    sync.fetch_older(fc, str(adir), 2)     # the other two of 10-12
    assert saved_ids(adir) == [10, 11, 12, 20]
    sync.fetch_older(fc, str(adir), 2)
    assert saved_ids(adir) == [1, 2, 10, 11, 12, 20]


# --- newer activities ----------------------------------------------------------

def test_fetch_newer(strava, fc, adir):
    add_activities(strava, 10)
    sync.refresh(fc, str(adir), batch_size=100)
    add_activities(strava, 3, first_id=11, start=START + timedelta(days=20))

    assert sync.fetch_newer(fc, str(adir)) == 3
    assert saved_ids(adir) == list(range(1, 14))
    assert state(adir)['newest'] == int((START + timedelta(days=22)).timestamp())
    _, before, after, limit = strava.calls_of("get_activities")[-1]
    assert before is None and after is not None and limit is None


def test_fetch_newer_finds_activity_in_the_same_second(strava, fc, adir):
    add_activities(strava, 1)
    sync.refresh(fc, str(adir), batch_size=100)
    strava.add_activity(id=99, start_date=START.strftime("%Y-%m-%dT%H:%M:%SZ"))
    sync.fetch_newer(fc, str(adir))
    assert saved_ids(adir) == [1, 99]


def test_cut_off_fetch_newer_starts_again(strava, fc, adir):
    add_activities(strava, 1)
    sync.refresh(fc, str(adir), batch_size=100)
    before = state(adir)
    add_activities(strava, 5, first_id=11, start=START + timedelta(days=5))

    strava.fail_after = 3
    with pytest.raises(exc.Fault):
        sync.fetch_newer(fc, str(adir))
    assert state(adir)['newest'] == before['newest']

    strava.fail_after = None
    sync.fetch_newer(fc, str(adir))
    assert saved_ids(adir) == [1, 11, 12, 13, 14, 15]


def test_refresh_checks_for_newer_at_most_hourly(strava, fc, adir):
    add_activities(strava, 3)
    sync.refresh(fc, str(adir), batch_size=100)
    calls = len(strava.calls)
    assert sync.refresh(fc, str(adir), batch_size=100) == 0
    assert len(strava.calls) == calls

    sync.refresh(fc, str(adir), batch_size=100, force=True)
    assert len(strava.calls) == calls + 1

    s = state(adir)
    s['checked'] = int(time.time()) - 3600
    sync.save_state(str(adir), s)
    sync.refresh(fc, str(adir), batch_size=100)
    assert len(strava.calls) == calls + 2


def test_athlete_without_activities(strava, fc, adir):
    assert sync.refresh(fc, str(adir), batch_size=100) == 0
    s = state(adir)
    assert s['reached_end'] is True and s['newest'] is None

    add_activities(strava, 2)
    assert sync.refresh(fc, str(adir), batch_size=100, force=True) == 2
    assert saved_ids(adir) == [1, 2]
    assert state(adir)['reached_end'] is True


# --- state from older versions, and resync ----------------------------------------

def cache_old_style(adir, n, complete):
    for i in range(n):
        when = START + timedelta(days=i)
        save_cached_activity(adir, make_activity(id=i + 1, start_date=when.strftime("%Y-%m-%dT%H:%M:%SZ")))
    if complete is not None:
        (adir / "activities" / "COMPLETE").write_text(str(complete))


def test_state_from_an_old_complete_cache(adir):
    cache_old_style(adir, 3, complete=1234567)
    s = state(adir)
    assert s['newest'] == int((START + timedelta(days=2)).timestamp())
    assert s['oldest'] == int(START.timestamp())
    assert s['oldest_ids'] == [1]
    # old versions also wrote the marker after stopping at 200 (DEBUG_MODE)
    assert s['reached_end'] is False
    assert s['checked'] == 1234567

    sync.save_state(str(adir), s)
    assert not (adir / "activities" / "COMPLETE").exists()
    assert state(adir) == s


def test_old_capped_cache_can_load_more(strava, fc, adir):
    # an old DEBUG_MODE sync: the newest 200 of 300, and the marker
    add_activities(strava, 300)
    for i in range(101, 301):
        when = START + timedelta(days=i - 1)
        save_cached_activity(adir, make_activity(id=i, start_date=when.strftime("%Y-%m-%dT%H:%M:%SZ")))
    (adir / "activities" / "COMPLETE").write_text(str(int(time.time())))
    assert sync.fetch_older(fc, str(adir), 200) == 100
    assert saved_ids(adir) == list(range(1, 301))
    assert state(adir)['reached_end'] is True


def test_state_from_an_old_cut_off_cache(strava, fc, adir):
    # an old first sync that was cut off: the newest ones, no marker
    add_activities(strava, 10)
    cache_old_style(adir, 0, complete=None)
    for i in range(6, 11):
        when = START + timedelta(days=i - 1)
        save_cached_activity(adir, make_activity(id=i, start_date=when.strftime("%Y-%m-%dT%H:%M:%SZ")))
    assert state(adir)['reached_end'] is False
    sync.fetch_older(fc, str(adir), 100)
    assert saved_ids(adir) == list(range(1, 11))


def test_broken_state_file_is_rebuilt(adir):
    cache_old_style(adir, 2, complete=None)
    (adir / "sync.json").write_text("{not json")
    assert state(adir)['newest'] == int((START + timedelta(days=1)).timestamp())


def test_resync_starts_from_the_newest(strava, fc, adir):
    add_activities(strava, 5)
    sync.fetch_older(fc, str(adir), None)
    detailed = adir / "activities" / "detailed"
    detailed.mkdir()
    strava.activities[3]['name'] = "Renamed"

    assert sync.resync(fc, str(adir)) == 5
    assert not detailed.exists()
    assert json.loads((adir / "activities" / "3.json").read_text())['name'] == "Renamed"
    assert state(adir)['reached_end'] is True


# --- in the app ---------------------------------------------------------------------

def test_first_search_fetches_one_batch(logged_in, strava, athlete_dir):
    add_activities(strava, 150)
    r = logged_in.post("/api/set_search", json={})
    assert r.status_code == 200
    assert json.loads(r.data)['syncing'] is True
    run_jobs(logged_in.application)
    assert saved_ids(athlete_dir) == list(range(51, 151))


def test_batch_size_from_environment(monkeypatch, instance_dir, strava):
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    monkeypatch.setenv("SYNC_BATCH_SIZE", "25")
    app = runquery.create_app()
    assert app.config['SYNC_BATCH_SIZE'] == 25

    client = app.test_client()
    log_in(client)
    add_activities(strava, 40)
    client.post("/api/set_search", json={})
    run_jobs(app)
    assert len(saved_ids(instance_dir / "athletes" / "4242")) == 25


def test_default_batch_size(app):
    assert app.config['SYNC_BATCH_SIZE'] == 100


@pytest.mark.parametrize("value", ["0", "-5", "many"])
def test_bad_batch_size(monkeypatch, instance_dir, value):
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    monkeypatch.setenv("SYNC_BATCH_SIZE", value)
    with pytest.raises(ValueError):
        runquery.create_app()

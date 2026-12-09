"""Starting, stopping and watching fetches: /api/sync, /api/sync_cancel
and /api/sync_status."""

from datetime import timedelta
import json
import time

import pytest

from conftest import run_jobs
from runquery import jobs, query, ratelimit
from test_sync import START, add_activities, saved_ids
from test_search_and_photos import search


def day(n):
    """the date of the activity added n days after START"""
    return (START + timedelta(days=n)).strftime("%Y-%m-%d")


def status(client):
    r = client.get("/api/sync_status")
    assert r.status_code == 200
    return json.loads(r.data)


def post_sync(client, body):
    return client.post("/api/sync", json=body)


@pytest.mark.parametrize("body, expected", [
    ({'kind': "older", 'count': 100}, ("older", 100)),
    ({'kind': "older", 'count': 1}, ("older", 1)),
    ({'kind': "older", 'count': None}, ("older", None)),
    ({'kind': "older"}, ("older", None)),
    ({'kind': "newer"}, ("newer", None)),
    ({'kind': "resync"}, ("resync", None)),
    ({'kind': "older", 'count': 0}, None),
    ({'kind': "older", 'count': -5}, None),
    ({'kind': "older", 'count': query.MAX_SYNC_COUNT + 1}, None),
    ({'kind': "older", 'count': "100"}, None),
    ({'kind': "older", 'count': 1.5}, None),
    ({'kind': "older", 'count': True}, None),
    ({'kind': "newer", 'count': 5}, None),
    ({'kind': "everything"}, None),
    ({}, None),
    ([], None),
    (None, None),
])
def test_parse_sync_request(body, expected):
    assert query.parse_sync_request(body) == expected


def test_invalid_request_queues_nothing(logged_in, athlete_dir):
    assert post_sync(logged_in, {'kind': "older", 'count': 0}).status_code == 400
    assert logged_in.post("/api/sync", data="junk").status_code == 400
    assert not (athlete_dir / "job.json").exists()


def test_load_more_and_load_all(logged_in, strava, athlete_dir):
    add_activities(strava, 500)
    search(logged_in)
    s = status(logged_in)
    assert (s['count'], s['reached_end'], s['job']) == (200, False, None)
    assert s['batch_size'] == 200
    assert s['newest'] == day(499) and s['oldest'] == day(300)

    r = post_sync(logged_in, {'kind': "older", 'count': 200})
    assert r.status_code == 200
    assert json.loads(r.data)['job'] == {'kind': "older", 'count': 200, 'done': 0, 'error': None}
    run_jobs(logged_in.application)
    s = status(logged_in)
    assert (s['count'], s['reached_end'], s['job']) == (400, False, None)
    assert s['oldest'] == day(100)

    post_sync(logged_in, {'kind': "older"})
    run_jobs(logged_in.application)
    s = status(logged_in)
    assert (s['count'], s['reached_end']) == (500, True)
    assert s['oldest'] == START.strftime("%Y-%m-%d")


def test_a_request_replaces_the_running_job(logged_in, strava, athlete_dir):
    add_activities(strava, 250)
    logged_in.post("/api/set_search", json={})        # queues the first batch
    post_sync(logged_in, {'kind': "older"})
    assert status(logged_in)['job']['count'] is None
    run_jobs(logged_in.application)
    assert len(saved_ids(athlete_dir)) == 250


def test_newer_with_nothing_fetched_is_the_first_batch(logged_in, strava, athlete_dir):
    add_activities(strava, 250)
    post_sync(logged_in, {'kind': "newer"})
    assert status(logged_in)['job']['kind'] == "older"
    assert status(logged_in)['job']['count'] == 200


def test_cancel(logged_in, strava, athlete_dir):
    add_activities(strava, 50)
    post_sync(logged_in, {'kind': "older"})
    r = logged_in.post("/api/sync_cancel")
    assert r.status_code == 200
    assert json.loads(r.data)['job'] is None
    assert not (athlete_dir / "token.json").exists()
    run_jobs(logged_in.application)
    assert strava.calls_of("get_activities") == []


def test_status_shows_a_failed_job_until_cancelled(logged_in, strava, athlete_dir):
    add_activities(strava, 50)
    strava.fail_after = 3
    post_sync(logged_in, {'kind': "older"})
    run_jobs(logged_in.application)
    assert status(logged_in)['job']['error'] == "simulated failure"
    logged_in.post("/api/sync_cancel")
    assert status(logged_in)['job'] is None


def test_status_shows_a_pause(logged_in, strava, athlete_dir):
    add_activities(strava, 50)
    post_sync(logged_in, {'kind': "older"})
    assert status(logged_in)['paused_until'] is None
    budget = ratelimit.Budget(logged_in.application.instance_path)
    wait = budget.exceeded()
    paused_until = status(logged_in)['paused_until']
    assert abs(paused_until - (time.time() + wait)) < 5


def test_no_pause_without_a_job(logged_in, strava):
    ratelimit.Budget(logged_in.application.instance_path).exceeded()
    assert status(logged_in)['paused_until'] is None


def test_status_tells_no_secrets(logged_in, strava):
    post_sync(logged_in, {'kind': "older"})
    s = status(logged_in)
    assert set(s) == {'count', 'newest', 'oldest', 'reached_end', 'job', 'paused_until', 'batch_size'}
    assert set(s['job']) == {'kind', 'count', 'done', 'error'}
    assert "token" not in json.dumps(s)


def test_status_of_a_new_athlete(logged_in):
    s = status(logged_in)
    assert s == {'count': 0, 'newest': None, 'oldest': None, 'reached_end': False,
                 'job': None, 'paused_until': None, 'batch_size': 200}


def test_search_doesnt_repeat_a_failed_fetch(logged_in, strava, athlete_dir):
    add_activities(strava, 50)
    strava.fail_after = 3
    logged_in.post("/api/set_search", json={})
    run_jobs(logged_in.application)
    calls = len(strava.calls_of("get_activities"))
    r = json.loads(logged_in.post("/api/set_search", json={}).data)
    assert r['syncing'] is False
    run_jobs(logged_in.application)
    assert len(strava.calls_of("get_activities")) == calls


def test_search_retries_a_failed_fetch_after_an_hour(logged_in, strava, athlete_dir):
    add_activities(strava, 50)
    strava.fail_after = 3
    logged_in.post("/api/set_search", json={})
    run_jobs(logged_in.application)
    job = jobs.load_job(str(athlete_dir))
    job['failed_at'] -= query.RETRY_FAILED_AFTER
    jobs.save_job(str(athlete_dir), job)
    strava.fail_after = None
    r = json.loads(logged_in.post("/api/set_search", json={}).data)
    assert r['syncing'] is True
    assert status(logged_in)['job']['kind'] == "older"
    run_jobs(logged_in.application)
    s = status(logged_in)
    assert s['job'] is None and s['count'] == 50


def test_retry_continues_a_started_resync(logged_in, strava, athlete_dir):
    add_activities(strava, 300)
    search(logged_in)
    strava.fail_after = 10
    post_sync(logged_in, {'kind': "resync"})
    run_jobs(logged_in.application)
    job = jobs.load_job(str(athlete_dir))
    assert job['error']
    job['failed_at'] -= query.RETRY_FAILED_AFTER
    jobs.save_job(str(athlete_dir), job)
    strava.fail_after = None
    logged_in.post("/api/set_search", json={})
    assert status(logged_in)['job']['kind'] == "older"
    run_jobs(logged_in.application)
    assert status(logged_in)['count'] == 300


def test_search_page_starts_the_first_batch(logged_in, strava, athlete_dir):
    add_activities(strava, 250)
    r = logged_in.get("/search")
    assert r.status_code == 200
    assert status(logged_in)['job'] == {'kind': "older", 'count': 200, 'done': 0, 'error': None}
    assert strava.calls_of("get_activities") == []       # in the background
    run_jobs(logged_in.application)
    assert status(logged_in)['count'] == 200


def test_search_page_has_the_sync_status(logged_in, strava):
    html = logged_in.get("/search").data.decode()
    assert 'src="/static/sync.js"' in html
    assert 'id="sync_status"' in html
    assert "sync_widget('sync_status', '/search', set_search)" in html


def test_sync_script_is_served(client):
    r = client.get("/static/sync.js")
    assert r.status_code == 200
    assert b"function sync_widget(" in r.data

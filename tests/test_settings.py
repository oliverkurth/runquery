"""The settings page, and the athlete's batch size."""

import json

import pytest

from conftest import run_jobs
from runquery import query
from test_sync import add_activities, saved_ids
from test_sync_api import post_sync, status


def set_batch_size(client, value):
    return client.post("/api/settings", json={'batch_size': value})


def test_sync_page(logged_in):
    r = logged_in.get("/sync")
    assert r.status_code == 200
    html = r.data.decode()
    assert 'src="/static/sync.js"' in html
    assert "sync_widget('sync_status', '/sync', null)" in html
    assert "id='batch_size' value='200'" in html
    assert f"isIntRange(value, 1, {query.MAX_SYNC_COUNT})" in html


def test_sync_page_requires_login(client):
    r = client.get("/sync")
    assert r.status_code == 302
    assert "strava.com" in r.headers['Location']


def test_set_batch_size(logged_in, athlete_dir):
    r = set_batch_size(logged_in, 25)
    assert r.status_code == 200
    assert json.loads(r.data) == {'batch_size': 25}
    assert json.loads((athlete_dir / "settings.json").read_text()) == {'batch_size': 25}
    assert status(logged_in)['batch_size'] == 25
    assert "id='batch_size' value='25'" in logged_in.get("/sync").data.decode()


@pytest.mark.parametrize("value", [0, -1, query.MAX_SYNC_COUNT + 1, "25", 2.5, True, None])
def test_invalid_batch_size(logged_in, athlete_dir, value):
    assert set_batch_size(logged_in, value).status_code == 400
    assert not (athlete_dir / "settings.json").exists()


@pytest.mark.parametrize("body", [None, [], {}, "junk"])
def test_invalid_settings_request(logged_in, body):
    assert logged_in.post("/api/settings", json=body).status_code == 400


def test_settings_requires_login(client):
    assert set_batch_size(client, 25).status_code == 401


def test_first_batch_uses_the_batch_size(logged_in, strava, athlete_dir):
    set_batch_size(logged_in, 30)
    add_activities(strava, 100)
    logged_in.get("/search")
    run_jobs(logged_in.application)
    assert len(saved_ids(athlete_dir)) == 30


def test_newer_with_nothing_fetched_uses_the_batch_size(logged_in, strava, athlete_dir):
    set_batch_size(logged_in, 30)
    add_activities(strava, 100)
    post_sync(logged_in, {'kind': "newer"})
    assert status(logged_in)['job']['count'] == 30


def test_broken_settings_file_means_defaults(logged_in, athlete_dir):
    athlete_dir.mkdir(parents=True, exist_ok=True)
    (athlete_dir / "settings.json").write_text("{not json")
    assert status(logged_in)['batch_size'] == 200
    (athlete_dir / "settings.json").write_text('{"batch_size": "lots"}')
    assert status(logged_in)['batch_size'] == 200


def test_saving_keeps_the_other_settings(logged_in, athlete_dir):
    athlete_dir.mkdir(parents=True, exist_ok=True)
    (athlete_dir / "settings.json").write_text('{"other": 1}')
    set_batch_size(logged_in, 25)
    assert json.loads((athlete_dir / "settings.json").read_text()) == {'other': 1, 'batch_size': 25}


def test_delete_athlete_removes_settings(logged_in, athlete_dir):
    set_batch_size(logged_in, 25)
    logged_in.post("/api/delete_athlete", json={})
    assert status(logged_in)['batch_size'] == 200


def test_settings_page_moved_to_sync(logged_in):
    r = logged_in.get("/settings")
    assert r.status_code == 301
    assert r.headers['Location'] == "/sync"

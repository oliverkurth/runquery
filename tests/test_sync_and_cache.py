import json
import os
import time

import pytest

import runquery
from conftest import ATHLETE_ID, log_in, save_cached_activity, make_activity
from runquery import query


# --- sync and delete endpoints -------------------------------------------------

@pytest.mark.parametrize("body, expect_all", [
    ({'all': True}, True),
    ({'all': False}, False),
    ({}, False),
    ({'all': "true"}, False),   # only a JSON true means "all"
])
def test_sync_activities_all_flag(logged_in, monkeypatch, body, expect_all):
    seen = []
    monkeypatch.setattr(query, "refresh_activities",
                        lambda client, athlete, force=False, all=False: seen.append((force, all)))
    r = logged_in.post("/api/sync_activities", json=body)
    assert r.status_code == 200
    assert seen == [(True, expect_all)]


def test_sync_activities_without_json_body(logged_in, monkeypatch):
    seen = []
    monkeypatch.setattr(query, "refresh_activities",
                        lambda client, athlete, force=False, all=False: seen.append(all))
    assert logged_in.post("/api/sync_activities", data="junk").status_code == 200
    assert seen == [False]


def test_sync_stores_activities(logged_in, strava, athlete_dir):
    strava.add_activity(id=11)
    strava.add_activity(id=12, name="Evening Ride", type="Ride")
    assert logged_in.post("/api/sync_activities", json={'all': True}).status_code == 200
    stored = sorted(p.name for p in (athlete_dir / "activities").glob("*.json"))
    assert stored == ["11.json", "12.json"]
    assert (athlete_dir / "activities" / "COMPLETE").exists()


def test_api_requires_login(client):
    assert client.post("/api/sync_activities", json={}).status_code == 401
    assert client.post("/api/delete_athlete", json={}).status_code == 401


def test_delete_athlete_removes_cached_data(logged_in, athlete_dir):
    save_cached_activity(athlete_dir, make_activity(id=5))
    assert logged_in.post("/api/delete_athlete", json={}).status_code == 200
    assert not athlete_dir.exists()


# --- detailed activity cache ---------------------------------------------------

def test_detailed_activity_is_cached(logged_in, strava, athlete_dir):
    strava.add_activity(id=21)
    assert logged_in.get("/activity?id=21").status_code == 200
    assert logged_in.get("/activity?id=21").status_code == 200
    assert strava.calls_of("get_activity") == [("get_activity", "21")]
    assert [p.name for p in (athlete_dir / "activities" / "detailed").iterdir()] == ["21.json"]


def test_full_refresh_clears_detailed_cache(logged_in, strava, athlete_dir):
    strava.add_activity(id=21)
    logged_in.get("/activity?id=21")
    assert (athlete_dir / "activities" / "detailed" / "21.json").exists()
    logged_in.post("/api/sync_activities", json={'all': True})
    assert not (athlete_dir / "activities" / "detailed").exists()


def test_recent_refresh_keeps_detailed_cache(logged_in, strava, athlete_dir):
    strava.add_activity(id=21)
    logged_in.get("/activity?id=21")
    logged_in.post("/api/sync_activities", json={'all': False})
    assert (athlete_dir / "activities" / "detailed" / "21.json").exists()


def test_unknown_activity_is_404(logged_in):
    assert logged_in.get("/activity?id=999").status_code == 404


def test_activity_page_makes_one_strava_call(logged_in, strava):
    strava.add_activity(id=21)
    logged_in.get("/settings")   # fetches and caches the athlete
    strava.calls.clear()
    logged_in.get("/activity?id=21")
    assert [c[0] for c in strava.calls] == ["get_activity"]


# --- athlete cache -----------------------------------------------------------------

def test_athlete_is_fetched_once(logged_in, strava):
    for _ in range(3):
        assert logged_in.get("/settings").status_code == 200
    assert len(strava.calls_of("get_athlete")) == 1


def test_stale_athlete_is_fetched_again(logged_in, strava, athlete_dir):
    logged_in.get("/settings")
    old = time.time() - query.ATHLETE_MAX_AGE - 60
    os.utime(athlete_dir / "athlete.json", (old, old))
    logged_in.get("/settings")
    assert len(strava.calls_of("get_athlete")) == 2


def test_new_login_fetches_athlete_again(logged_in, strava):
    logged_in.get("/settings")
    strava.athlete['id'] = ATHLETE_ID + 1
    log_in(logged_in)
    logged_in.get("/settings")
    assert len(strava.calls_of("get_athlete")) == 2
    with logged_in.session_transaction() as s:
        assert s['athlete_id'] == ATHLETE_ID + 1


def test_cached_athlete_keeps_preferences(app, logged_in):
    logged_in.get("/settings")
    with app.app_context():
        athlete = query.load_cached_athlete(ATHLETE_ID)
    assert athlete.id == ATHLETE_ID
    assert athlete.measurement_preference == "meters"


def test_missing_athlete_cache(app):
    with app.app_context():
        assert query.load_cached_athlete(None) is None
        assert query.load_cached_athlete(12345) is None


# --- app configuration -----------------------------------------------------------

@pytest.mark.parametrize("value, enabled", [
    ("", False), ("false", False), ("0", False), ("no", False),
    ("1", True), ("true", True), ("TRUE", True), ("yes", True),
])
def test_debug_mode_values(monkeypatch, instance_dir, value, enabled):
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    monkeypatch.setenv("DEBUG_MODE", value)
    app = runquery.create_app()
    assert app.config.get('DEBUG_MODE', False) is enabled


def test_debug_mode_limits_sync(monkeypatch, instance_dir, strava):
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    monkeypatch.setenv("DEBUG_MODE", "true")
    client = runquery.create_app().test_client()
    log_in(client)
    client.post("/api/sync_activities", json={'all': True})
    assert strava.calls_of("get_activities")[-1][2] == 200


def test_make_dirs_is_idempotent(tmp_path):
    d = tmp_path / "a" / "b"
    query.make_dirs(str(d))
    query.make_dirs(str(d))
    assert d.is_dir()


def test_make_dirs_reports_real_errors(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(FileExistsError):
        query.make_dirs(str(f))

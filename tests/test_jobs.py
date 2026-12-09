"""The background jobs: runquery.jobs, and how the app uses them."""

import fcntl
import json
import os
import stat
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import ATHLETE_ID, ACCESS_TOKEN, REFRESH_TOKEN, FakeClient, FakeStrava, run_jobs
from runquery import jobs, sync
from stravalib import exc
from test_sync import add_activities, saved_ids
from test_search_and_photos import search


def token(expires_in=6 * 3600, access=ACCESS_TOKEN):
    return {'access_token': access, 'refresh_token': REFRESH_TOKEN,
            'expires_at': int(time.time()) + expires_in}


class Setup:
    """An instance dir and a worker whose clients talk to fake stravas,
    one for each access token."""

    def __init__(self, instance):
        self.instance = str(instance)
        self.stravas = {ACCESS_TOKEN: FakeStrava()}
        self.renewed = []
        self.worker = jobs.Worker(self.instance, make_client=self.client, renew_token=self.renew)

    def client(self, access_token):
        return FakeClient(self.stravas[access_token])

    def renew(self, refresh_token):
        self.renewed.append(refresh_token)
        new = token(access="renewed-token")
        self.stravas["renewed-token"] = self.stravas[ACCESS_TOKEN]
        return new

    def adir(self, athlete_id=ATHLETE_ID):
        return jobs.athlete_dir(self.instance, athlete_id)

    def job(self, athlete_id=ATHLETE_ID):
        return jobs.load_job(self.adir(athlete_id))

    def enqueue(self, kind, count=None, athlete_id=ATHLETE_ID, tok=None, **kw):
        return jobs.enqueue(self.instance, athlete_id, kind, tok or token(), count=count, **kw)


@pytest.fixture
def setup(tmp_path):
    return Setup(tmp_path / "instance")


@pytest.fixture
def strava1(setup):
    return setup.stravas[ACCESS_TOKEN]


# --- queue ---------------------------------------------------------------------------

def test_enqueue_writes_job_and_private_token(setup):
    job = setup.enqueue("older", count=100)
    assert job['kind'] == "older" and job['count'] == 100 and job['done'] == 0
    assert setup.job() == job
    tfile = os.path.join(setup.adir(), "token.json")
    assert stat.S_IMODE(os.stat(tfile).st_mode) == 0o600
    assert json.load(open(tfile))['access_token'] == ACCESS_TOKEN


def test_running_job_is_kept_but_gets_the_newer_token(setup):
    setup.enqueue("older", count=100)
    job = setup.enqueue("newer", tok=token(access="other"))
    assert job['kind'] == "older"
    assert jobs.load_token(setup.adir())['access_token'] == "other"
    assert setup.enqueue("resync", replace=True)['kind'] == "resync"


def test_unknown_kind(setup):
    with pytest.raises(ValueError):
        setup.enqueue("everything")


def test_cancel(setup, strava1):
    add_activities(strava1, 5)
    setup.enqueue("older", count=100)
    jobs.cancel(setup.instance, ATHLETE_ID)
    assert setup.job() is None
    assert jobs.load_token(setup.adir()) is None
    assert setup.worker.run_once() is False
    assert strava1.calls == []


# --- steps ---------------------------------------------------------------------------

def test_all_runs_in_pages(setup, strava1):
    add_activities(strava1, 450)
    setup.enqueue("older")
    assert setup.worker.run_once()
    assert setup.job()['done'] == 200
    assert setup.worker.run_once()
    # 199 new ones, and the oldest of the first page again
    assert setup.job()['done'] == 399
    assert setup.worker.run_once()
    assert setup.job() is None
    assert saved_ids(Path(setup.adir())) == list(range(1, 451))
    # one request for each page
    assert [c[3] for c in strava1.calls_of("get_activities")] == [200, 200, 200]
    assert strava1.requests == 3
    assert jobs.load_token(setup.adir()) is None
    assert setup.worker.run_once() is False


def test_count_is_split_into_pages(setup, strava1):
    add_activities(strava1, 1000)
    setup.enqueue("older", count=250)
    setup.worker.run_all()
    assert len(saved_ids(Path(setup.adir()))) == 250
    assert [c[3] for c in strava1.calls_of("get_activities")] == [200, 51]
    assert strava1.requests == 2


def test_jobs_take_turns(setup, strava1):
    other = FakeStrava()
    setup.stravas["other-token"] = other
    add_activities(strava1, 600)
    add_activities(other, 100)
    setup.enqueue("older")
    setup.enqueue("older", count=100, athlete_id=77, tok=token(access="other-token"))
    setup.worker.run_once()
    # the later, small job is done after one round; the big one goes on
    assert setup.job(77) is None
    assert setup.job()['done'] == 200


def test_newer_job(setup, strava1):
    add_activities(strava1, 3)
    setup.enqueue("older", count=100)
    setup.worker.run_all()
    add_activities(strava1, 2, first_id=10, start=datetime(2026, 6, 1, tzinfo=timezone.utc))
    setup.enqueue("newer")
    setup.worker.run_all()
    assert saved_ids(Path(setup.adir())) == [1, 2, 3, 10, 11]


def test_resync_resets_only_once(setup, strava1):
    add_activities(strava1, 300)
    setup.enqueue("older")
    setup.worker.run_all()
    detailed = os.path.join(setup.adir(), "activities", "detailed")
    os.makedirs(detailed)
    setup.enqueue("resync")
    setup.worker.run_once()
    assert not os.path.exists(detailed)
    for _ in range(3):
        setup.worker.run_once()
    assert setup.job() is None
    assert sync.load_state(setup.adir())['reached_end'] is True


def test_failure_stops_the_job(setup, strava1):
    add_activities(strava1, 300)
    strava1.fail_after = 10
    setup.enqueue("older")
    setup.worker.run_once()
    job = setup.job()
    assert job['error'] == "simulated failure"
    assert jobs.load_token(setup.adir()) is None
    assert setup.worker.pending() == []
    # a failed job is replaced by the next one
    strava1.fail_after = None
    assert setup.enqueue("older")['error'] is None
    setup.worker.run_all()
    assert len(saved_ids(Path(setup.adir()))) == 300


def test_unauthorized(setup, strava1, monkeypatch):
    # even a token the worker renewed is dropped: it doesn't work
    setup.enqueue("older", tok=token(expires_in=60))

    def refused(*args, **kwargs):
        raise exc.AccessUnauthorized("401")
    monkeypatch.setattr(FakeClient, "get_activities", refused)
    setup.worker.run_once()
    assert setup.renewed
    assert setup.job()['error'] == "unauthorized"
    assert jobs.load_token(setup.adir()) is None


def test_missing_token(setup, strava1):
    setup.enqueue("older")
    jobs.delete_token(setup.adir())
    setup.worker.run_once()
    assert setup.job()['error'] == "unauthorized"


def test_worker_renews_token_and_keeps_it(setup, strava1):
    add_activities(strava1, 3)
    setup.enqueue("older", tok=token(expires_in=60))
    setup.worker.run_all()
    assert setup.renewed == [REFRESH_TOKEN]
    assert setup.job() is None
    # kept, so the session can take it over
    assert jobs.load_token(setup.adir())['access_token'] == "renewed-token"


def test_step_skips_a_deleted_athlete(setup, strava1):
    setup.enqueue("older")
    shutil.rmtree(setup.adir())
    setup.worker.step(ATHLETE_ID)
    assert not os.path.exists(setup.adir())


# --- worker thread -------------------------------------------------------------------

def run_thread(worker):
    t = threading.Thread(target=worker.run, daemon=True)
    t.start()
    return t


def wait_for(cond, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_worker_thread_runs_queued_jobs(tmp_path):
    setup = Setup(tmp_path / "instance")
    setup.worker.idle_wait = 0.05
    add_activities(setup.stravas[ACCESS_TOKEN], 5)
    run_thread(setup.worker)
    setup.enqueue("older", count=100)
    assert wait_for(lambda: setup.job() is None)
    assert len(saved_ids(Path(setup.adir()))) == 5


def test_only_one_process_runs_the_worker(tmp_path):
    setup = Setup(tmp_path / "instance")
    setup.worker.idle_wait = 0.05
    setup.worker.lock_wait = 0.05
    add_activities(setup.stravas[ACCESS_TOKEN], 5)
    os.makedirs(setup.instance)
    with open(os.path.join(setup.instance, "worker.lock"), "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        run_thread(setup.worker)
        setup.enqueue("older", count=100)
        time.sleep(0.3)
        assert setup.job() is not None
        fcntl.flock(held, fcntl.LOCK_UN)
    # the holder went away: this one takes over
    assert wait_for(lambda: setup.job() is None)


# --- in the app ----------------------------------------------------------------------

def test_search_queues_first_batch_once(logged_in, strava, athlete_dir):
    add_activities(strava, 5)
    r1 = json.loads(logged_in.post("/api/set_search", json={}).data)
    r2 = json.loads(logged_in.post("/api/set_search", json={}).data)
    assert r1['syncing'] and r2['syncing']
    assert r1['results'] == []
    assert strava.calls_of("get_activities") == []
    run_jobs(logged_in.application)
    r3 = json.loads(logged_in.post("/api/set_search", json={}).data)
    assert r3['syncing'] is False and len(r3['results']) == 5
    assert len(strava.calls_of("get_activities")) == 1


def test_search_queues_newer_after_an_hour(logged_in, strava, athlete_dir):
    add_activities(strava, 2)
    search(logged_in)
    state = sync.load_state(str(athlete_dir))
    state['checked'] -= 3600
    sync.save_state(str(athlete_dir), state)
    r = json.loads(logged_in.post("/api/set_search", json={}).data)
    assert r['syncing'] is True
    assert jobs.load_job(str(athlete_dir))['kind'] == "newer"


def test_logout_cancels_the_job(logged_in, strava, athlete_dir):
    add_activities(strava, 5)
    logged_in.post("/api/set_search", json={})
    assert (athlete_dir / "token.json").exists()
    logged_in.post("/logout")
    assert not (athlete_dir / "job.json").exists()
    assert not (athlete_dir / "token.json").exists()


def test_delete_athlete_removes_job_and_token(logged_in, strava, athlete_dir):
    logged_in.post("/api/set_search", json={})
    assert logged_in.post("/api/delete_athlete", json={}).status_code == 200
    assert not athlete_dir.exists()
    run_jobs(logged_in.application)
    assert not athlete_dir.exists()


def test_session_takes_over_a_renewed_token(logged_in, strava, athlete_dir):
    search(logged_in)
    # a job renewed the token, and finished
    jobs.save_token(str(athlete_dir), token(expires_in=7 * 3600, access="from-worker"))
    logged_in.get("/settings")
    with logged_in.session_transaction() as sess:
        assert sess['token_struct']['access_token'] == "from-worker"
    assert not (athlete_dir / "token.json").exists()


def test_session_shares_its_renewed_token(logged_in, strava, athlete_dir):
    add_activities(strava, 300)
    search(logged_in)
    logged_in.post("/api/sync_activities", json={'all': True})
    with logged_in.session_transaction() as sess:
        sess['token_struct'] = dict(sess['token_struct'], expires_at=int(time.time()) - 10)
    jobs.save_token(str(athlete_dir), dict(jobs.load_token(str(athlete_dir)), expires_at=int(time.time()) - 10))
    logged_in.get("/settings")
    assert strava.calls_of("refresh_access_token")
    with logged_in.session_transaction() as sess:
        renewed = sess['token_struct']['expires_at']
    # the job still runs, and got the renewed token
    assert jobs.load_token(str(athlete_dir))['expires_at'] == renewed

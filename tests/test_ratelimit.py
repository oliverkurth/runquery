"""Pacing background work by Strava's rate limits: runquery.ratelimit."""

import json
import os
import threading
from pathlib import Path

import pytest

import runquery
from conftest import ACCESS_TOKEN, FakeClient, log_in
from runquery import jobs, query, ratelimit
from stravalib.client import Client as RealClient
from test_jobs import Setup
from test_sync import add_activities, saved_ids
from test_search_and_photos import search


# 2026-03-04 10:05:00 UTC: 10 minutes left in the quarter
NOW = 1772618700
assert NOW % 900 == 300


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def headers(short, long, limits=(100, 1000), read=True):
    prefix = "X-ReadRateLimit" if read else "X-RateLimit"
    return {f"{prefix}-Usage": f"{short},{long}",
            f"{prefix}-Limit": f"{limits[0]},{limits[1]}"}


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def budget(tmp_path, clock):
    return ratelimit.Budget(str(tmp_path), clock=clock)


# --- the budget ----------------------------------------------------------------------

def test_unknown_usage_doesnt_wait(budget):
    assert budget.wait() == 0


def test_records_read_limits_for_get(budget, tmp_path):
    budget.record({**headers(5, 50), **headers(1, 2, limits=(200, 2000), read=False)}, "GET")
    saved = json.load(open(tmp_path / "ratelimit.json"))
    assert (saved['short_usage'], saved['short_limit'], saved['long_usage']) == (5, 100, 50)


def test_response_without_headers_changes_nothing(budget, tmp_path):
    budget.record({}, "GET")
    assert not (tmp_path / "ratelimit.json").exists()


def test_threads_record_at_the_same_time(budget, tmp_path):
    """ requests and the sync worker run in threads of one process """
    errors = []

    def record():
        try:
            for i in range(50):
                budget.record(headers(i, i), "GET")
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=record) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert json.load(open(tmp_path / "ratelimit.json"))['short_limit'] == 100
    assert sorted(os.listdir(tmp_path)) == ["ratelimit.json"]


def test_below_the_share_doesnt_wait(budget):
    budget.record(headers(69, 799), "GET")
    assert budget.wait() == 0


def test_short_share_used_waits_for_the_quarter(budget):
    budget.record(headers(70, 100), "GET")
    assert budget.wait() == 600


def test_daily_share_used_waits_for_the_day(budget):
    budget.record(headers(10, 800), "GET")
    assert budget.wait() == 86400 - 10 * 3600 - 5 * 60


def test_usage_of_an_old_quarter_doesnt_count(budget, clock):
    budget.record(headers(99, 100), "GET")
    clock.now += 600
    assert budget.wait() == 0


def test_usage_of_an_old_day_doesnt_count(budget, clock):
    budget.record(headers(99, 999), "GET")
    clock.now += 86400
    assert budget.wait() == 0


def test_429_blocks_until_the_quarter(budget, clock):
    assert budget.exceeded() == 600
    assert budget.wait() == 600
    clock.now += 600
    assert budget.wait() == 0


def test_429_with_daily_limit_used_blocks_until_the_day(budget):
    budget.record(headers(20, 1000), "GET")
    assert budget.exceeded() == 86400 - 10 * 3600 - 5 * 60


# --- the worker ----------------------------------------------------------------------

@pytest.fixture
def paced(tmp_path, clock):
    """a worker whose budget runs on the fake clock, with clients that
    report to that budget"""
    setup = Setup(tmp_path / "instance")
    budget = ratelimit.Budget(setup.instance, clock=clock)
    setup.worker.budget = budget
    setup.worker.make_client = lambda access_token: FakeClient(
        setup.stravas[access_token], rate_limiter=budget.record)
    return setup


def test_worker_pauses_when_the_share_is_used(paced, clock):
    strava = paced.stravas[ACCESS_TOKEN]
    add_activities(strava, 1000)
    strava.usage = (70, 100)
    paced.enqueue("older")
    assert paced.worker.run_once() is False      # one page, then pause
    assert strava.requests == 1
    assert paced.worker.run_once() is False
    assert strava.requests == 1

    clock.now += 600                              # the next quarter
    strava.usage = (1, 101)
    paced.worker.run_all()
    assert paced.job() is None
    assert len(saved_ids(Path(paced.adir()))) == 1000


def test_429_pauses_the_job(paced, clock):
    strava = paced.stravas[ACCESS_TOKEN]
    add_activities(strava, 300)
    paced.enqueue("older")
    strava.too_many = True
    assert paced.worker.run_once() is False
    job = paced.job()
    assert job['error'] is None                   # not failed: paused
    assert jobs.load_token(paced.adir()) is not None
    assert paced.worker.budget.wait() == 600

    strava.too_many = False
    assert paced.worker.run_once() is False       # still waiting
    clock.now += 600
    paced.worker.run_all()
    assert paced.job() is None
    assert len(saved_ids(Path(paced.adir()))) == 300


def test_429_mid_job_keeps_the_count(paced, clock):
    strava = paced.stravas[ACCESS_TOKEN]
    add_activities(strava, 1000)
    paced.enqueue("older", count=300)
    paced.worker.run_once()
    assert paced.job()['done'] == 200
    strava.too_many = True
    paced.worker.run_once()
    clock.now += 900
    strava.too_many = False
    paced.worker.run_all()
    assert len(saved_ids(Path(paced.adir()))) == 300


# --- in the app ----------------------------------------------------------------------

def test_app_clients_report_to_the_budget(real_client_app):
    app = real_client_app
    with app.app_context():
        client = query.strava_client(app.instance_path, "x")
    # the real Client class: the fake one isn't installed in this test
    assert isinstance(client, RealClient)
    limiter = client.protocol.rate_limiter
    assert limiter.__func__ is ratelimit.Budget.record
    assert limiter.__self__.fname == os.path.join(app.instance_path, "ratelimit.json")


@pytest.fixture
def real_client_app(monkeypatch, instance_dir):
    # like conftest's app, but with stravalib's real Client (makes no requests)
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    return runquery.create_app()


def test_requests_and_jobs_record_usage(logged_in, strava, instance_dir):
    client = logged_in
    strava.add_activity(id=21)
    strava.usage = (7, 70)
    search(client)                       # the job
    assert json.load(open(instance_dir / "ratelimit.json"))['short_usage'] == 7
    strava.usage = (8, 71)
    client.get("/activity?id=21")        # a request
    assert json.load(open(instance_dir / "ratelimit.json"))['short_usage'] == 8

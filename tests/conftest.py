"""Shared fixtures: an app with its own instance directory per test, and a
fake Strava client, so tests never talk to Strava."""

import copy
import json
import os
import tempfile
import time
import urllib.parse
from datetime import datetime

import pytest
import requests

# runquery reads these at import time and creates a module-level app.
# Use test values, and keep that app's instance directory out of the tree.
os.environ['FLASK_SECRET_KEY'] = "test-secret-key"
os.environ['STRAVA_CLIENT_SECRET'] = "test-client-secret"
os.environ['INSTANCE_DIR'] = tempfile.mkdtemp(prefix="runquery-test-")
for _name in ("SESSION_COOKIE_SECURE", "SERVER_NAME", "SYNC_BATCH_SIZE", "PROXY_COUNT"):
    os.environ.pop(_name, None)

import runquery  # noqa: E402
from runquery import jobs, query  # noqa: E402
from stravalib import exc, model  # noqa: E402
from stravalib.client import Client as RealClient  # noqa: E402


ATHLETE_ID = 4242
ACCESS_TOKEN = "test-access-token"
REFRESH_TOKEN = "test-refresh-token"


def make_activity(**overrides):
    """A synthetic activity as Strava returns it (JSON-like dict)."""
    d = {
        'id': 1001,
        'name': "Morning Run",
        'type': "Run",
        'distance': 10000.0,
        'moving_time': 3000,
        'elapsed_time': 3300,
        'total_elevation_gain': 50.0,
        'average_speed': 10000.0 / 3000,
        'start_date': "2026-01-02T08:00:00Z",
        'start_date_local': "2026-01-02T09:00:00Z",
        'start_latlng': [47.0, 8.0],
        'external_id': None,
        'workout_type': None,
        'map': {'id': "m1", 'summary_polyline': "_p~iF~ps|U_ulLnnqC_mqNvxq`@", 'polyline': None},
    }
    d.update(overrides)
    return d


def start_epoch(d):
    return datetime.fromisoformat(d['start_date']).timestamp()


def make_photo(**overrides):
    d = {
        'unique_id': "photo-1",
        'urls': {'2048': "https://photos.example/p1.jpg"},
        'sizes': {'2048': [2048, 1536]},
        'caption': "",
        'created_at': "2026-01-02T08:10:00Z",
        'location': None,
    }
    d.update(overrides)
    return d


def make_stream(data):
    return {'data': data, 'series_type': "time", 'original_size': len(data), 'resolution': "high"}


def to_model(cls, d):
    return cls.model_validate(copy.deepcopy(d))


class FakeStrava:
    """State behind the fake client: what Strava "has", and what was asked."""

    def __init__(self):
        self.athlete = {'id': ATHLETE_ID, 'firstname': "Test", 'lastname': "Athlete",
                        'measurement_preference': "meters", 'date_preference': "%m/%d/%Y"}
        self.activities = {}          # id -> activity dict
        self.photos = {}              # activity id -> [photo dict]
        self.streams = {}             # activity id -> {type: stream dict}
        self.token_expires_at = time.time() + 6 * 3600
        self.calls = []
        # when set, listing activities fails after this many were returned
        self.fail_after = None
        # rate limit usage reported with each response: (15 min, day)
        self.usage = (1, 1)
        self.limits = (100, 1000)
        # when set, requests are answered with 429 Too Many Requests
        self.too_many = False
        self.requests = 0

    def add_activity(self, **overrides):
        d = make_activity(**overrides)
        self.activities[d['id']] = d
        return d

    def calls_of(self, name):
        return [c for c in self.calls if c[0] == name]


class FakeClient:
    """Stands in for stravalib.client.Client inside runquery.query."""

    def __init__(self, strava, access_token=None, rate_limiter=None):
        self.strava = strava
        self.access_token = access_token
        self.rate_limiter = rate_limiter

    def _request(self):
        """One request to the API: report the usage, maybe refuse it."""
        self.strava.requests += 1
        headers = {
            'X-ReadRateLimit-Usage': f"{self.strava.usage[0]},{self.strava.usage[1]}",
            'X-ReadRateLimit-Limit': f"{self.strava.limits[0]},{self.strava.limits[1]}",
        }
        if self.rate_limiter is not None:
            self.rate_limiter(headers, "GET")
        if self.strava.too_many:
            response = requests.Response()
            response.status_code = 429
            raise exc.Fault("429 Client Error: Too Many Requests", response=response)

    def _token(self):
        return {'access_token': ACCESS_TOKEN, 'refresh_token': REFRESH_TOKEN,
                'expires_at': self.strava.token_expires_at}

    def authorization_url(self, **kwargs):
        return RealClient().authorization_url(**kwargs)

    def exchange_code_for_token(self, client_id, client_secret, code):
        self.strava.calls.append(("exchange_code_for_token", code))
        if code == "bad-code":
            raise exc.Fault("400 Bad Request: invalid code")
        return self._token()

    def refresh_access_token(self, client_id, client_secret, refresh_token):
        self.strava.calls.append(("refresh_access_token",))
        self.strava.token_expires_at = time.time() + 6 * 3600
        return self._token()

    def get_athlete(self):
        self.strava.calls.append(("get_athlete",))
        return to_model(model.DetailedAthlete, self.strava.athlete)

    def get_activities(self, before=None, after=None, limit=None):
        """Like strava: newest first, but oldest first when only "after" is
        given; both bounds exclusive. Lazy, so a cut-off can be simulated."""
        self.strava.calls.append(("get_activities", before, after, limit))
        found = [(start_epoch(d), d) for d in self.strava.activities.values()]
        if before is not None:
            found = [x for x in found if x[0] < before.timestamp()]
        if after is not None:
            found = [x for x in found if x[0] > after.timestamp()]
        found.sort(key=lambda x: x[0], reverse=(after is None or before is not None))
        if limit:
            found = found[:limit]
        for n, (_, d) in enumerate(found):
            if n % 200 == 0:
                self._request()        # a page
            if self.strava.fail_after is not None and n >= self.strava.fail_after:
                raise exc.Fault("simulated failure")
            yield to_model(model.SummaryActivity, d)
        if len(found) % 200 == 0 and (not limit or len(found) < limit):
            self._request()            # the empty or short last page

    def get_activity(self, activity_id):
        self.strava.calls.append(("get_activity", str(activity_id)))
        self._request()
        d = self.strava.activities.get(int(activity_id))
        if d is None:
            raise exc.ObjectNotFound("404 Not Found")
        return to_model(model.DetailedActivity, d)

    def get_activity_photos(self, activity_id, size=None, only_instagram=False):
        self.strava.calls.append(("get_activity_photos", str(activity_id), size))
        self._request()
        return [to_model(model.ActivityPhoto, p) for p in self.strava.photos.get(int(activity_id), [])]

    def get_activity_streams(self, activity_id, types=None, **kwargs):
        self.strava.calls.append(("get_activity_streams", str(activity_id)))
        self._request()
        streams = self.strava.streams.get(int(activity_id), {})
        return {t: to_model(model.Stream, s) for t, s in streams.items()}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never talk to Strava, not even by mistake."""
    def refuse(*args, **kwargs):
        raise RuntimeError("a test tried to make a real HTTP request")
    monkeypatch.setattr(requests.Session, "request", refuse)


@pytest.fixture(autouse=True)
def no_worker_thread(monkeypatch):
    """Tests run the queued jobs themselves, with run_jobs()."""
    monkeypatch.setattr(jobs, "start_worker", lambda worker: None)


def run_jobs(app):
    query.make_worker(app.instance_path).run_all()


@pytest.fixture
def strava(monkeypatch):
    fake = FakeStrava()
    monkeypatch.setattr(query, "Client",
                        lambda access_token=None, rate_limiter=None: FakeClient(fake, access_token, rate_limiter))
    return fake


@pytest.fixture
def instance_dir(tmp_path):
    return tmp_path / "instance"


@pytest.fixture
def app(monkeypatch, instance_dir, strava):
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    app = runquery.create_app()
    app.config['TESTING'] = True
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def login_state(client, page=None):
    """Start a login and return the OAuth state the app sent to Strava."""
    url = "/login" if page is None else "/login?page=" + urllib.parse.quote(page, safe="")
    r = client.get(url)
    assert r.status_code == 302
    return query_params(r.headers['Location'])['state']


def query_params(url):
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}


def log_in(client, page=None):
    state = login_state(client, page)
    r = client.get("/authorized?code=good-code&state=" + state +
                   ("" if page is None else "&page=" + urllib.parse.quote(page, safe="")))
    assert r.status_code == 302
    return r


@pytest.fixture
def logged_in(client):
    log_in(client)
    return client


@pytest.fixture
def athlete_dir(instance_dir):
    return instance_dir / "athletes" / str(ATHLETE_ID)


def save_cached_activity(athlete_dir, d):
    """Put an activity into the local cache, as a sync would."""
    activities_dir = athlete_dir / "activities"
    activities_dir.mkdir(parents=True, exist_ok=True)
    (activities_dir / f"{d['id']}.json").write_text(to_model(model.SummaryActivity, d).model_dump_json())


class Athlete:
    """Minimal athlete for calling the formatting functions directly."""

    def __init__(self, measurement_preference="meters", date_preference=None):
        self.id = ATHLETE_ID
        self.measurement_preference = measurement_preference
        self.date_preference = date_preference

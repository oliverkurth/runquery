import html
import json
import re
import time
import urllib.parse

import pytest

from conftest import (ACCESS_TOKEN, REFRESH_TOKEN, log_in, login_state,
                      query_params, save_cached_activity, make_activity, make_photo)
from runquery import query


# --- activity ids end up in file paths -------------------------------------

@pytest.mark.parametrize("bad_id", [
    "../../../1/activities/2", "/absolute/dir", "12a", "", " 12", "²", "１２", "12\n",
])
def test_activity_page_rejects_non_numeric_ids(logged_in, strava, bad_id):
    r = logged_in.get("/activity?id=" + urllib.parse.quote(bad_id))
    assert r.status_code == 404
    assert strava.calls_of("get_activity") == []


def test_activity_page_rejects_missing_id(logged_in):
    assert logged_in.get("/activity").status_code == 404


def test_activity_page_path_id_creates_nothing(logged_in, tmp_path):
    target = tmp_path / "outside"
    logged_in.get("/activity?id=" + urllib.parse.quote(str(target)))
    assert not target.exists()


def test_get_photos_ignores_non_numeric_ids(logged_in, strava, athlete_dir):
    save_cached_activity(athlete_dir, make_activity(id=5))
    r = logged_in.get("/api/get_photos?id=" + urllib.parse.quote("../5,１２,5x"))
    assert r.status_code == 200
    assert json.loads(r.data) == []
    assert strava.calls_of("get_activity_photos") == []


@pytest.mark.parametrize("value, expected", [
    ("123", True), ("0", True), (None, False), ("", False), ("-1", False),
    ("1.5", False), ("²", False), ("１２", False), ("12\n", False),
])
def test_is_activity_id(value, expected):
    assert query.is_activity_id(value) is expected


# --- post-login redirect stays on this site ---------------------------------

@pytest.mark.parametrize("page, expected", [
    ("https://evil.example", "/search"),
    ("//evil.example", "/search"),
    ("/\\evil.example", "/search"),
    ("\\\\evil.example", "/search"),
    ("/\t/evil.example", "/search"),
    ("/\n/evil.example", "/search"),
    ("javascript:alert(1)", "/search"),
    ("", "/search"),
    (None, "/search"),
    ("/sync", "/sync"),
    ("/activity?id=5", "/activity?id=5"),
])
def test_local_page(page, expected):
    assert query.local_page(page) == expected


@pytest.mark.parametrize("page, expected", [
    ("https://evil.example", "/search"),
    ("//evil.example", "/search"),
    ("/sync", "/sync"),
])
def test_login_redirects_only_to_local_pages(client, page, expected):
    r = log_in(client, page)
    assert r.headers['Location'] == expected


def test_login_link_does_not_carry_external_page(client):
    r = client.get("/login?page=" + urllib.parse.quote("https://evil.example", safe=""))
    redirect_uri = query_params(r.headers['Location'])['redirect_uri']
    assert query_params(redirect_uri)['page'] == "/search"


# --- OAuth state (login CSRF) ------------------------------------------------

def test_authorized_without_state_is_refused(client, strava):
    assert client.get("/authorized?code=good-code").status_code == 400
    assert strava.calls_of("exchange_code_for_token") == []


def test_authorized_with_wrong_state_is_refused(client, strava):
    login_state(client)
    assert client.get("/authorized?code=good-code&state=wrong").status_code == 400
    assert strava.calls_of("exchange_code_for_token") == []


def test_state_is_single_use(client):
    state = login_state(client)
    assert client.get("/authorized?code=good-code&state=" + state).status_code == 302
    assert client.get("/authorized?code=good-code&state=" + state).status_code == 400


def test_state_from_another_browser_is_refused(app, client):
    state = login_state(client)
    other = app.test_client()
    assert other.get("/authorized?code=good-code&state=" + state).status_code == 400


def test_authorization_url_has_state(client):
    r = client.get("/login")
    assert len(query_params(r.headers['Location'])['state']) >= 32


@pytest.mark.parametrize("params", ["error=access_denied", "", "code="])
def test_declined_login_shows_message(client, strava, params):
    state = login_state(client)
    r = client.get("/authorized?state=" + state + "&" + params)
    assert r.status_code == 400
    assert b"Try again" in r.data
    assert strava.calls_of("exchange_code_for_token") == []


# --- permissions, which people can uncheck on strava's page -------------------

def test_login_asks_for_public_and_private_activities_separately(client):
    params = query_params(client.get("/login").headers['Location'])
    assert set(params['scope'].split(",")) == {"profile:read_all", "activity:read", "activity:read_all"}
    assert params['approval_prompt'] == "auto"


@pytest.mark.parametrize("scope", [
    "read,activity:read,activity:read_all,profile:read_all",
    "read,activity:read,profile:read_all",
    "read,activity:read",
    "read,activity:read_all",
    "read activity:read",
])
def test_login_works_without_private_activities(client, scope):
    state = login_state(client)
    r = client.get("/authorized", query_string={'code': "good-code", 'state': state, 'scope': scope})
    assert r.status_code == 302
    assert client.get("/sync").status_code == 200


@pytest.mark.parametrize("scope", ["", "read", "read,profile:read_all", "read,activity:write"])
def test_login_without_any_activities_is_explained(client, strava, scope):
    state = login_state(client)
    r = client.get("/authorized", query_string={'code': "good-code", 'state': state,
                                                'scope': scope, 'page': "/activity?id=5"})
    assert r.status_code == 403
    assert b"permission to view your activities" in r.data
    assert strava.calls_of("exchange_code_for_token") == []

    # trying again shows strava's permissions page, and keeps the page
    link = html.unescape(re.search(r'href="([^"]+)"', r.get_data(as_text=True)).group(1))
    params = query_params(client.get(link).headers['Location'])
    assert params['approval_prompt'] == "force"
    assert query_params(params['redirect_uri'])['page'] == "/activity?id=5"


def log_in_with_scope(client, scope):
    state = login_state(client)
    r = client.get("/authorized", query_string={'code': "good-code", 'state': state, 'scope': scope})
    assert r.status_code == 302


def found_ids(client):
    r = client.post("/api/set_search", json={})
    assert r.status_code == 200
    return {a['id'] for a in r.get_json(force=True)['results']}


PUBLIC, PRIVATE, ONLY_ME = 1, 2, 3

@pytest.fixture
def cached(strava, athlete_dir):
    """ a public activity and private ones, fetched earlier """
    for id, values in [(PUBLIC, {'private': False, 'visibility': "everyone"}),
                       (PRIVATE, {'private': True}),      # older ones have no visibility
                       (ONLY_ME, {'private': True, 'visibility': "only_me"})]:
        d = strava.add_activity(id=id, total_photo_count=1, **values)
        strava.photos[id] = [make_photo(unique_id=f"photo-{id}")]
        save_cached_activity(athlete_dir, d)


NO_PRIVATE = "read,activity:read,profile:read_all"
WITH_PRIVATE = "read,activity:read,activity:read_all,profile:read_all"

def test_private_activities_fetched_before_are_hidden(client, strava, cached):
    log_in_with_scope(client, NO_PRIVATE)
    assert found_ids(client) == {PUBLIC}
    assert client.get(f"/activity?id={PUBLIC}").status_code == 200
    for id in (PRIVATE, ONLY_ME):
        assert client.get(f"/activity?id={id}").status_code == 404
    r = client.get(f"/api/get_photos?id={PUBLIC},{PRIVATE},{ONLY_ME}")
    assert [p['activity_id'] for p in r.get_json(force=True)] == [PUBLIC]
    assert [c[1] for c in strava.calls_of("get_activity_photos")] == [str(PUBLIC)]


def test_private_activities_are_back_when_allowed_again(client, cached):
    log_in_with_scope(client, NO_PRIVATE)
    assert found_ids(client) == {PUBLIC}
    log_in_with_scope(client, WITH_PRIVATE)
    assert found_ids(client) == {PUBLIC, PRIVATE, ONLY_ME}
    assert client.get(f"/activity?id={ONLY_ME}").status_code == 200


def test_failed_token_exchange_shows_message(client):
    state = login_state(client)
    r = client.get("/authorized?code=bad-code&state=" + state)
    assert r.status_code == 400
    assert b"Try again" in r.data


# --- server-side sessions -----------------------------------------------------

def test_session_cookie_has_no_tokens(client, instance_dir):
    log_in(client)
    cookie = client.get_cookie("session").value
    assert ACCESS_TOKEN not in cookie and REFRESH_TOKEN not in cookie
    stored = b"".join(p.read_bytes() for p in (instance_dir / "sessions").iterdir())
    assert ACCESS_TOKEN.encode() in stored


def test_session_dir_is_private(client, instance_dir):
    log_in(client)
    sessions = instance_dir / "sessions"
    assert sessions.stat().st_mode & 0o777 == 0o700
    for f in sessions.iterdir():
        assert f.stat().st_mode & 0o777 == 0o600


def test_session_id_changes_on_login(app, client):
    login_state(client)
    before = client.get_cookie("session").value
    log_in(client)
    after = client.get_cookie("session").value
    assert before != after

    # the id from before login doesn't give access
    other = app.test_client()
    other.set_cookie("session", before)
    r = other.get("/sync")
    assert r.status_code == 302
    assert r.headers['Location'].startswith("https://www.strava.com/oauth/authorize")


def test_logged_in_session_works(logged_in):
    assert logged_in.get("/sync").status_code == 200


def test_unknown_session_id_is_not_logged_in(client):
    client.set_cookie("session", "x" * 43)
    assert client.get("/sync").status_code == 302


def test_session_cookie_flags(client):
    cookie = client.get("/login").headers['Set-Cookie']
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    assert "Secure" not in cookie


def test_session_cookie_secure_option(monkeypatch, instance_dir):
    import runquery
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "true")
    app = runquery.create_app()
    cookie = app.test_client().get("/login").headers['Set-Cookie']
    assert "Secure" in cookie


def test_token_refresh_does_not_log_tokens(logged_in, strava, capsys):
    strava.token_expires_at = time.time() - 10
    # expire the token stored in the session
    with logged_in.session_transaction() as s:
        token = dict(s['token_struct'])
        token['expires_at'] = time.time() - 10
        s['token_struct'] = token
    assert logged_in.get("/sync").status_code == 200
    assert strava.calls_of("refresh_access_token")
    out = capsys.readouterr().out
    assert ACCESS_TOKEN not in out and REFRESH_TOKEN not in out


# --- escaping ------------------------------------------------------------------

def test_activity_name_is_escaped(logged_in, strava):
    strava.add_activity(id=7, name="<img src=x onerror=alert(1)> & Co")
    r = logged_in.get("/activity?id=7")
    assert r.status_code == 200
    assert b"<img src=x" not in r.data
    assert b"&lt;img src=x onerror=alert(1)&gt; &amp; Co" in r.data


# --- CSRF: write actions need POST ---------------------------------------------

@pytest.mark.parametrize("url", ["/api/sync?kind=resync", "/api/sync_cancel", "/api/settings",
                                 "/api/delete_athlete"])
def test_write_endpoints_reject_get(logged_in, url):
    assert logged_in.get(url).status_code == 405


# --- logout ----------------------------------------------------------------------

def test_logout_ends_session(logged_in, instance_dir):
    sid = logged_in.get_cookie('session').value
    r = logged_in.post("/logout")
    assert r.status_code == 303
    assert r.headers['Location'] == "/"
    assert logged_in.get_cookie('session') is None

    # the stored session is gone, so the old id doesn't work either
    stored = b"".join(p.read_bytes() for p in (instance_dir / "sessions").iterdir())
    assert ACCESS_TOKEN.encode() not in stored
    logged_in.set_cookie('session', sid)
    r = logged_in.get("/sync")
    assert r.status_code == 302
    assert r.headers['Location'].startswith("https://www.strava.com/oauth/authorize")


def test_logout_needs_post(logged_in):
    assert logged_in.get("/logout").status_code == 405
    assert logged_in.get("/sync").status_code == 200


def test_logout_when_logged_out(client):
    assert client.post("/logout").status_code == 303


def test_logout_button_only_when_logged_in(client):
    assert b'action="/logout"' not in client.get("/").data
    log_in(client)
    assert b'action="/logout"' in client.get("/sync").data

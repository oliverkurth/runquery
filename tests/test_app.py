"""App setup: the health check, and running behind a reverse proxy."""

import pytest

import runquery
from conftest import query_params


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.data == b"ok"


def test_hello_is_gone(client):
    assert client.get("/hello").status_code == 404


def make_app(monkeypatch, instance_dir, proxy_count):
    monkeypatch.setenv("INSTANCE_DIR", str(instance_dir))
    if proxy_count is None:
        monkeypatch.delenv("PROXY_COUNT", raising=False)
    else:
        monkeypatch.setenv("PROXY_COUNT", proxy_count)
    return runquery.create_app()


FORWARDED = {'X-Forwarded-Proto': "https", 'X-Forwarded-Host': "runquery.example",
             'X-Forwarded-For': "203.0.113.5"}


def login_redirect_uri(app):
    r = app.test_client().get("/login", headers=FORWARDED)
    assert r.status_code == 302
    return query_params(r.headers['Location'])['redirect_uri']


def test_behind_a_proxy_the_callback_is_https(monkeypatch, instance_dir, strava):
    app = make_app(monkeypatch, instance_dir, "1")
    assert login_redirect_uri(app).startswith("https://runquery.example/authorized")


def test_without_a_proxy_forwarded_headers_are_ignored(monkeypatch, instance_dir, strava):
    app = make_app(monkeypatch, instance_dir, None)
    assert login_redirect_uri(app).startswith("http://localhost/authorized")


@pytest.mark.parametrize("value", ["-1", "many"])
def test_bad_proxy_count(monkeypatch, instance_dir, value):
    with pytest.raises(ValueError):
        make_app(monkeypatch, instance_dir, value)

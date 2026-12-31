# runquery
A web app that lets you search for your strava activities by location, name, distance and others

## Run with Docker

The image runs Gunicorn as an unprivileged user, and works with rootless
Docker as well as regular Docker.

1. Register an API application with Strava, at
   https://www.strava.com/settings/api. Its "Authorization Callback Domain"
   must be the host name people use to reach the app.
2. Copy `app.env.example` to `app.env` and set `STRAVA_CLIENT_SECRET` to
   the application's client secret.
3. Build and start it:

   ```
   docker compose up -d --build
   ```

   Building runs the test suite; the build fails if a test fails.

The app then listens on `127.0.0.1:8282` on the host. It is meant to run
behind a reverse proxy, like nginx, that handles HTTPS. The proxy must pass
on the `Host` header and set `X-Forwarded-For` and `X-Forwarded-Proto`: the
URL that Strava sends people back to after logging in is built from them.

| Setting | Where | Default | Purpose |
|---|---|---|---|
| `RUNQUERY_BIND` | shell or `.env` | `127.0.0.1` | Host address to listen on; `0.0.0.0` opens it to the network |
| `RUNQUERY_PORT` | shell or `.env` | `8282` | Host port |
| `STRAVA_CLIENT_SECRET` | `app.env` | | Required |
| `FLASK_SECRET_KEY` | `app.env` | generated | Signs the session cookies |
| `SESSION_COOKIE_SECURE` | `app.env` | `false` | Set to `true` once the site is served over HTTPS |
| `PROXY_COUNT` | `app.env` | `1` | Reverse proxies in front of the app; `0` if none |
| `SYNC_BATCH_SIZE` | `app.env` | `200` | Activities a new user gets first, and each "Load more" fetches |

With `SESSION_COOKIE_SECURE=true`, browsers never send the session cookie
over plain HTTP. Leave it unset for plain HTTP, or logins won't stick.

### Data

Everything the app keeps is in the named volume `runquery-data`, mounted
at `/data`: the sessions, the activities fetched from Strava, and, unless
`FLASK_SECRET_KEY` is set, a generated secret key.

To move the data of an older installation (its instance directory) into
the volume, stop the app and run:

```
tar -C <old instance directory> -c . | docker compose run --rm -T --entrypoint tar runquery -x -C /data
docker compose up -d
```

## Install it as an app

Phones and desktop browsers can install runquery as an app that opens in its
own window: in Chrome "Add to Home screen" or "Install", in Safari "Add to
Home Screen". This needs HTTPS with a certificate the device trusts. There is
no service worker, so the app needs a connection to the server.

The manifest is `runquery/static/manifest.webmanifest`, the icons are in
`runquery/static/img/`. `icon.svg` is the source of the PNG files; the
maskable icon and the Apple touch icon are the same drawing without the
rounded corners.

## How it works

Sessions, including the Strava tokens, are stored on the server in
`sessions/` in the data directory. The browser only gets a cookie with a
random session id.

On Strava's login page, people can uncheck "private activities". The app
then works without the activities that only they can see, and without the
parts of routes inside their privacy zones. Private activities that were
fetched before are hidden, but stay on the server, and still count on the
Sync page, until "Load everything again" there has finished. To change the
permissions later, open `/login?ask=1`. That applies to the browser it is
done in; others follow when they log in again.

After logging in, a new user gets only their newest activities, 200 by
default. The Search and Sync pages show how many are loaded, with
buttons to load the next 200 or all of them. Users can change that number
on the Sync page; `SYNC_BATCH_SIZE` sets the default.

New activities are looked for when a user searches, at most once an hour.
Changes made on Strava to older activities, and activities deleted there,
are picked up with "Load everything again" on the Sync page.

Activities are fetched in the background, by a worker thread in the app.
When the app runs in several processes, only one of them runs the worker.

The worker keeps within Strava's rate limits, which count for the whole
app. When 70% of the 15-minute limit or 80% of the daily limit is used,
it pauses until the limit resets, and leaves the rest for people using
the app.

While a fetch is queued or running, the athlete's Strava token is also
kept in `token.json` in the athlete's directory, readable only by the app.

## Development

Run the app with Flask's development server:

```
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp app.env.example app.env    # set STRAVA_CLIENT_SECRET and FLASK_SECRET_KEY
set -a && . ./app.env && set +a
FLASK_APP=runquery INSTANCE_DIR=./instance .venv/bin/flask run -h 0.0.0.0 -p 8282
```

Without a reverse proxy, leave `PROXY_COUNT` unset.

### Running the tests

The tests use a fake Strava client, so they need no Strava account,
secrets or network access:

```
.venv/bin/python -m pytest
```

The tests of the page scripts in `tests/js` need Node.js (on Debian, the
`nodejs` package). Without it, they are skipped, except in CI.

GitHub Actions (`.github/workflows/ci.yml`) runs the tests, including the
page-script tests, on every push and pull request. It also builds the Docker
image and checks that the container answers on `/healthz`.

## License

Apache License 2.0, see `LICENSE`. The libraries in `runquery/static/vendor/`
keep their own licenses (Leaflet: BSD-2-Clause; Bootstrap, Leaflet.encoded,
Masonry and imagesLoaded: MIT); `VERSIONS` there lists them with their sources.

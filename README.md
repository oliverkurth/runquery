# runquery
A web app that lets you search for your strava activities by location, name, distance and others

# Build

Create a file called `app.env` with your keys:

```
FLASK_SECRET_KEY=<your secret flask key>
STRAVA_CLIENT_SECRET=<your secret strava client key>
SERVERNAME=<IP:PORT>
```

The `FLASK_SECRET_KEY` is a random string that you generate once. For example, you can use `pwgen 32`. See [Flask Configuration Handling](https://flask.palletsprojects.com/en/3.0.x/config/)

The `STRAVA_CLIENT_SECRET` is the secret key you get from strava when you register your app. See https://developers.strava.com/ .

`SERVERNAME` is the IP and port where you install your app.

Sessions, including the Strava tokens, are stored on the server in
`sessions/` inside the instance directory. The browser only gets a cookie
with a random session id.

If the app is served over HTTPS, also set `SESSION_COOKIE_SECURE=true`.
This keeps browsers from ever sending the session cookie over plain HTTP.
Leave it unset for plain HTTP, or logins won't stick.

After logging in, a new user gets only their newest activities, 100 by
default. The search and settings pages show how many are loaded, with
buttons to load the next 100 or all of them. Users can change that number
in their settings; `SYNC_BATCH_SIZE` sets the default.

New activities are looked for when a user searches, at most once an hour.
Changes made on Strava to older activities, and activities deleted there,
are picked up with "Load everything again" in the settings.

Activities are fetched in the background, by a worker thread in the app.
Under uwsgi this needs `--enable-threads`. When the app runs in several
processes, only one of them runs the worker.

The worker keeps within Strava's rate limits, which count for the whole
app. When 70% of the 15-minute limit or 80% of the daily limit is used,
it pauses until the limit resets, and leaves the rest for people using
the app.

While a fetch is queued or running, the athlete's Strava token is also
kept in `token.json` in the athlete's directory in the instance
directory, readable only by the app.

## For development

`docker build -t runquery-flask -f Dockerfile.flask .`

Then test it with:

`docker run --rm -v $(pwd):/usr/src/app/ --env-file ./app.env -p 8282:8282 runquery-flask`

## Running the tests

The tests use a fake Strava client, so they need no Strava account,
secrets or network access:

```
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

The tests of the page scripts in `tests/js` need Node.js (on Debian, the
`nodejs` package). Without it, they are skipped.

## For production

`docker build -t runquery .`

Then run it with:

`docker-compose up`.



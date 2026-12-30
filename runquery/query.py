#!/usr/bin/env python

import stravalib
from stravalib.client import Client
from stravalib.exc import AccessUnauthorized, ObjectNotFound
from stravalib import unit_helper
from flask import (
    Blueprint, flash, g, redirect, render_template, request, session, url_for, current_app
)
import os
import glob
import json
from datetime import datetime
import time
import shutil
import calendar
import datetime as dt
import math
from bisect import bisect_left
import re
import secrets
import hmac

from markupsafe import escape

from . import jobs, ratelimit, sync


CLIENT_ID="3724"
# we want an exception if unset
CLIENT_SECRET=os.environ['STRAVA_CLIENT_SECRET']

# this app refreshes tokens itself (see refresh_token()), so stravalib's
# automatic refresh isn't used: don't let it warn about that on every request
os.environ.setdefault('SILENCE_TOKEN_WARNINGS', "true")

bp = Blueprint("query", __name__)


# helper to create directory tree without complains when it exists:
def make_dirs(d):
    os.makedirs(d, exist_ok=True)

class NoToken(Exception):
    pass

ACTIVITY_ID_RE = re.compile(r"[0-9]+")

def is_activity_id(value):
    """ activity ids end up in file paths, so allow only ASCII digits """
    return value is not None and ACTIVITY_ID_RE.fullmatch(value) is not None

def local_page(page, default="/search"):
    """ return page if it is a path on this site, else default.
        Guards the post-login redirect against sending users to other sites. """
    if not page or not page.startswith("/") or page.startswith("//"):
        return default
    # browsers treat '\\' like '/' and drop tabs and newlines, so these
    # could turn the path into '//other.site'
    if "\\" in page or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in page):
        return default
    return page

# what we ask for on login. People can uncheck any of these on Strava's
# page. activity:read_all adds the activities only they can see, and
# activity:read is listed too, so it can be granted without the other.
SCOPES = ["profile:read_all", "activity:read", "activity:read_all"]

def is_granted(scope, *wanted):
    """ whether the scopes that strava says were granted include one of
        those wanted. If it doesn't say, assume they do. """
    if scope is None:
        return True
    # separated by commas in the redirect, by spaces in the token response
    return not set(wanted).isdisjoint(re.split(r"[,\s]+", scope))

def is_hidden(a):
    """ whether an activity fetched earlier must not be shown: it is
        private, and this login has no access to private activities """
    return (session.get('hide_private', False)
            and (bool(a.private) or a.visibility == "only_me"))

@bp.route("/authorized")
def authorized():
    # the state must match the one we put into the authorization url,
    # otherwise this could be someone else's login (login CSRF)
    expected_state = session.pop('oauth_state', None)
    state = request.args.get('state') or ""
    if not expected_state or not hmac.compare_digest(state, expected_state):
        return 'Login failed: invalid or expired state. <a href="/">Try again</a>', 400

    # strava sends error=access_denied when the user declines
    code = request.args.get('code')
    if request.args.get('error') or not code:
        return 'Login cancelled. <a href="/">Try again</a>', 400

    page = local_page(request.args.get('page'))
    scope = request.args.get('scope')
    if not is_granted(scope, "activity:read", "activity:read_all"):
        retry = escape(url_for("query.show_login", page=page, ask=1))
        return ("runquery needs permission to view your activities. Private "
                f'activities are optional. <a href="{retry}">Try again</a>'), 403

    client = Client()
    try:
        token_struct = client.exchange_code_for_token(
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            code=code
        )
    except stravalib.exc.Fault as e:
        print(f"token exchange failed: {e}")
        return 'Login failed. <a href="/">Try again</a>', 400

    session['token_struct'] = token_struct
    session['hide_private'] = not is_granted(scope, "activity:read_all")
    # this may be a different athlete than before
    session.pop('athlete_id', None)
    # new session id on login, so an id planted before login is useless.
    # (regenerate() skips empty sessions, so do this after storing the token)
    current_app.session_interface.regenerate(session)
    return redirect(page, code=302)

def strava_authorize_url(page=None, ask=False):
    """ where to log in. With ask, strava shows the permissions even if the
        user has already answered that, so they can change them. """
    client = Client()
    url = url_for("query.authorized", _external=True, page=page)
    state = secrets.token_urlsafe(32)
    session['oauth_state'] = state
    return client.authorization_url(
        approval_prompt="force" if ask else "auto",
        scope=SCOPES,
        client_id=CLIENT_ID,
        redirect_uri=url,
        state=state)

def strava_login(page=None, ask=False):
    authorize_url = strava_authorize_url(page, ask=ask)
    return redirect(authorize_url, code=302)

def refresh_token(client):
    token_struct = session.get('token_struct')
    try:
        expires_at = token_struct['expires_at']
        refresh_token=token_struct['refresh_token']
    except KeyError:
        raise NoToken
    if time.time() > expires_at:
        refresh_response = client.refresh_access_token(
            client_id=CLIENT_ID,
            client_secret=CLIENT_SECRET,
            refresh_token=refresh_token)
        session['token_struct'] = refresh_response
        # never log the response itself, it contains the tokens
        print(f"refreshed token, expires at {refresh_response.get('expires_at')}")

def strava_client(instance_path, access_token):
    """ a client for the Strava API. It reports the rate limit usage to
        the app's budget, instead of stravalib's default limiter, which
        sleeps in the middle of a request when a limit is reached.
        (Client is looked up when called, so tests can replace it.) """
    return Client(access_token=access_token,
                  rate_limiter=ratelimit.Budget(instance_path).record)

def athlete_path(athlete_id):
    return jobs.athlete_dir(current_app.instance_path, athlete_id)

def renew_token(refresh_token):
    """ a new access token, for the background worker """
    return Client().refresh_access_token(
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        refresh_token=refresh_token)

def share_token():
    """ while a background job runs, the session and the worker both use
        the athlete's token, and renewing it may make the older refresh
        token invalid: take the worker's if it is newer, and give the
        worker ours after renewing it. Returns what to call after
        refresh_token(). """
    athlete_id = session.get('athlete_id')
    if athlete_id is None:
        return lambda: None
    adir = athlete_path(athlete_id)
    if jobs.load_token(adir) is None:
        return lambda: None
    with jobs.athlete_lock(current_app.instance_path, athlete_id):
        stored = jobs.load_token(adir)
        if stored is None:
            return lambda: None
        if stored['expires_at'] > session['token_struct'].get('expires_at', 0):
            session['token_struct'] = stored
        if not jobs.is_active(jobs.load_job(adir)):
            # left by a job that renewed it: the session has it now
            jobs.delete_token(adir)
            return lambda: None

    expires_at = session['token_struct']['expires_at']
    def after_refresh():
        if session['token_struct']['expires_at'] == expires_at:
            return
        with jobs.athlete_lock(current_app.instance_path, athlete_id):
            if jobs.load_token(adir) is not None:
                jobs.save_token(adir, session['token_struct'])
    return after_refresh

def create_context():
    token_struct = session.get('token_struct')
    if token_struct == None:
        raise NoToken

    try:
        token_struct['access_token']
    except KeyError:
        raise NoToken

    after_refresh = share_token()
    client = strava_client(current_app.instance_path, session['token_struct']['access_token'])
    refresh_token(client)
    after_refresh()

    athlete = load_cached_athlete(session.get('athlete_id'))
    if athlete is None:
        athlete = client.get_athlete()

        athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
        make_dirs(athlete_dir)
        with open(os.path.join(athlete_dir, "athlete.json"), "w") as f:
            f.write(athlete.model_dump_json())
        session['athlete_id'] = athlete.id

    # for the navbar
    g.athlete = athlete
    return client, athlete

# how long the cached athlete.json is used before fetching it again
ATHLETE_MAX_AGE = 3600

def load_cached_athlete(athlete_id):
    """ return the athlete saved by create_context() for this session,
        or None if there is none or it is too old """
    if athlete_id is None:
        return None
    fname = os.path.join(current_app.instance_path, "athletes", str(int(athlete_id)), "athlete.json")
    try:
        if time.time() - os.path.getmtime(fname) > ATHLETE_MAX_AGE:
            return None
        with open(fname, "r") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return stravalib.model.DetailedAthlete.model_validate(d)

def delete_athlete(athlete):
    athlete_dir = athlete_path(athlete.id)
    # not while the worker is in the middle of a step for this athlete
    with jobs.athlete_lock(current_app.instance_path, athlete.id):
        if os.path.isdir(athlete_dir):
            shutil.rmtree(athlete_dir)

def get_saved_activity_ids(athlete):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    activities_dir = os.path.join(athlete_dir, "activities")

    files = glob.glob(os.path.join(activities_dir, "*.json"))
    ids = [int(os.path.basename(fname).split(".")[0]) for fname in files]
    ids.sort()

    return ids

def dir_is_complete(directory, force, max_age=None):
    if not force:
        completed_file = os.path.join(directory, "COMPLETE")
        if os.path.isfile(completed_file):
            if max_age == None:
                return True
            with open(completed_file) as f:
                last_sync = int(f.read() or 0)
                if (int(time.time()) - last_sync) < max_age:
                    print(f"{directory}: last refresh was less than {max_age} seconds ago and force=False")
                    return True
    return False

def dir_set_complete(directory):
    completed_file = os.path.join(directory, "COMPLETE")
    # timestamp into file
    with open(completed_file, "w") as f:
        f.write(f"{int(time.time())}")

def queue_job(athlete, kind, count=None, replace=False):
    return jobs.enqueue(current_app.instance_path, athlete.id, kind,
                        session['token_struct'], count=count, replace=replace)

# a search tries a failed fetch again after this many seconds
RETRY_FAILED_AFTER = 3600

SETTINGS_FILE = "settings.json"

def load_settings(athlete):
    return jobs.read_json(os.path.join(athlete_path(athlete.id), SETTINGS_FILE)) or {}

def batch_size_of(athlete):
    """ how many activities the first batch and each "load more" fetch:
        the athlete's choice, or the app's default """
    size = load_settings(athlete).get('batch_size')
    if valid_count(size):
        return size
    return current_app.config['SYNC_BATCH_SIZE']

def queue_refresh(athlete, force=False):
    """ queue what a search needs: the first batch for a new athlete, or
        new activities. Returns the athlete's job, or None. """
    job = jobs.load_job(athlete_path(athlete.id))
    if jobs.is_active(job):
        return job
    if job is not None:
        if time.time() - job.get('failed_at', 0) < RETRY_FAILED_AFTER:
            # the failure is shown until the user dismisses it or starts
            # another fetch; searching again shouldn't repeat it right away
            return job
        # finish what failed. A resync that started has reset the state:
        # going on with older activities continues it.
        kind = job['kind']
        if kind == "resync" and job.get('started'):
            kind = "older"
        count = None
        if job['count'] is not None:
            count = max(1, job['count'] - job['done'])
        return queue_job(athlete, kind, count=count)
    needed = sync.refresh_needed(athlete_path(athlete.id), batch_size_of(athlete), force=force)
    if needed is None:
        return None
    kind, count = needed
    return queue_job(athlete, kind, count=count)

# most activities one "load more" may ask for
MAX_SYNC_COUNT = 100000

def valid_count(count):
    # bool is an int in python
    return type(count) is int and 1 <= count <= MAX_SYNC_COUNT

def parse_sync_request(body):
    """ the job a user asked for in POST /api/sync, as (kind, count), or
        None if the request is invalid """
    if not isinstance(body, dict):
        return None
    kind = body.get('kind')
    count = body.get('count')
    if kind not in jobs.KINDS:
        return None
    if kind != "older":
        return (kind, None) if count is None else None
    if count is None:
        return (kind, None)
    if not valid_count(count):
        return None
    return (kind, count)

def day_of(seconds):
    if seconds is None:
        return None
    return sync.from_epoch(seconds).strftime("%Y-%m-%d")

def sync_status(athlete):
    adir = athlete_path(athlete.id)
    state = sync.load_state(adir)
    job = jobs.load_job(adir)
    paused_until = None
    if jobs.is_active(job):
        wait = ratelimit.Budget(current_app.instance_path).wait()
        if wait > 0:
            paused_until = int(time.time() + wait)
    if job is not None:
        job = {k: job.get(k) for k in ('kind', 'count', 'done', 'error')}
    return {
        'count': len(get_saved_activity_ids(athlete)),
        'newest': day_of(state['newest']),
        'oldest': day_of(state['oldest']),
        'reached_end': state['reached_end'],
        'job': job,
        'paused_until': paused_until,
        'batch_size': batch_size_of(athlete),
    }

def make_worker(instance_path):
    return jobs.Worker(instance_path,
                       make_client=lambda access_token: strava_client(instance_path, access_token),
                       renew_token=renew_token)

@bp.before_app_request
def start_worker():
    # started by the first request, so under uwsgi it runs in a worker
    # process, not in the master that forks them
    jobs.start_worker(make_worker(current_app.instance_path))

def load_saved_activity(athlete, id):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    with open(os.path.join(athlete_dir, "activities", f"{id}.json"), "r") as f:
        return stravalib.model.SummaryActivity.model_validate(json.load(f))

def load_activities(client, athlete, num=25, start=0):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    activities_dir = os.path.join(athlete_dir, "activities")

    ids = get_saved_activity_ids(athlete)
    ids = ids[::-1]            # reverse
    if num != None:
        ids = ids[start:start+num] # slice

    activities = []
    for id in ids:
        with open(os.path.join(activities_dir, f"{id}.json"), "r") as f:
            d = json.load(f)
        activity = stravalib.model.SummaryActivity.model_validate(d)
        if not is_hidden(activity):
            activities.append(activity)

    return activities

def refresh_photos(client, athlete, activity_id, force=False, size=None):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    activities_dir = os.path.join(athlete_dir, "activities")
    photos_dir = os.path.join(activities_dir, activity_id, "photos" , "0" if size == None else str(size))

    if not os.path.isdir(photos_dir):
        make_dirs(photos_dir)

    if dir_is_complete(photos_dir, force):
        return

    photos = client.get_activity_photos(activity_id, size=size)
    for photo in photos:
        with open(os.path.join(photos_dir, f"{photo.unique_id}.json"), "w") as f:
            f.write(photo.model_dump_json())

    dir_set_complete(photos_dir)

def load_photos(client, athlete, activity_id, size=None):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    activities_dir = os.path.join(athlete_dir, "activities")
    photos_dir = os.path.join(activities_dir, activity_id, "photos" , "0" if size == None else str(size))

    photos = []
    files = glob.glob(os.path.join(photos_dir, "*.json"))
    for fname in files:
        with open(fname, "r") as f:
            try:
                d = json.load(f)
            except json.decoder.JSONDecodeError as e:
                print(f"could not load json file {fname}")
                print(e)
                continue

        photos.append(stravalib.model.ActivityPhoto.model_validate(d))

    return photos

def refresh_streams(client, athlete, activity_id, force=False):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    activities_dir = os.path.join(athlete_dir, "activities")
    streams_dir = os.path.join(activities_dir, activity_id, "streams")

    if not os.path.isdir(streams_dir):
        make_dirs(streams_dir)

    if dir_is_complete(streams_dir, force):
        return

    types = ["time", "latlng"]
    stream = client.get_activity_streams(activity_id, types=types)
    for type in types:
        if not type in stream:
            continue
        with open(os.path.join(streams_dir, f"{type}.json"), "w") as f:
            f.write(stream[type].model_dump_json())

    dir_set_complete(streams_dir)

def load_streams(client, athlete, activity_id):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    activities_dir = os.path.join(athlete_dir, "activities")
    streams_dir = os.path.join(activities_dir, activity_id, "streams")

    streams = {}
    files = glob.glob(os.path.join(streams_dir, "*.json"))
    for fname in files:
        stream_type = os.path.basename(fname)[0:-5]
        if not stream_type in ["time", "latlng"]:
            continue
        try:
            with open(fname, "r") as f:
                d = json.load(f)
            streams[stream_type] = stravalib.model.Stream.model_validate(d)
        except json.decoder.JSONDecodeError as e:
            print(f"could not load json file {fname}")
            print(e)

    return streams

# activity types shown with speed instead of pace, and matched by the
# "ride" search filter. MountainBikeRide, GravelRide etc. are only in
# sport_type; their type is Ride.
RIDE_TYPES = {"Ride", "VirtualRide", "EBikeRide", "Handcycle", "Velomobile"}

# the search's type filter: its name in the request (type_<name>), its
# label, and the Strava activity types it matches
TYPE_FILTERS = {
    'run': ("Run", {"Run"}),
    'ride': ("Ride", RIDE_TYPES),
    'hike': ("Hike", {"Hike"}),
    'walk': ("Walk", {"Walk"}),
    'swim': ("Swim", {"Swim"}),
    'kayak': ("Kayak", {"Kayaking"}),
}

def wanted_types(filter):
    """ the Strava types the search asks for; empty for all types """
    wanted = set()
    for name, (label, types) in TYPE_FILTERS.items():
        if filter.get(f"type_{name}"):
            wanted |= types
    return wanted

def activity_type(a):
    """ the activity type as a plain string, e.g. "Run" """
    return a.type.root if a.type is not None else ""

def is_ride(a):
    return activity_type(a) in RIDE_TYPES

# stravalib gives distances, speeds and durations as plain numbers in
# meters, meters/second and seconds; turn them into pint quantities to
# convert and compute with them. Strava leaves some of them out for
# activities without GPS, count those as 0.
def distance_of(a):
    return unit_helper.meters(a.distance or 0.0)

def gain_of(a):
    return unit_helper.meters(a.total_elevation_gain or 0.0)

def elapsed_of(a):
    return unit_helper.seconds(int(a.elapsed_time or 0))

def speed_of(a):
    return unit_helper.meters_per_second(a.average_speed or 0.0)

def _duration_str(seconds):
    return str(dt.timedelta(seconds=int(seconds or 0)))

def _pace_str(minutes, unit):
    """ format a pace given in decimal minutes per unit as m:ss, e.g. 5.5 -> '5:30 /km' """
    total = int(round(minutes * 60))
    return f"{total // 60}:{total % 60:02d} /{unit}"

def short(quantity, digits):
    """ a quantity with short units: 7.17 km, 43 m, 12.00 km/h, 11.18 mph """
    return f"{quantity:.{digits}f~P}".replace("mi/h", "mph")

def activity_dict(athlete, a):
    distance_m = distance_of(a)
    elapsed_time = elapsed_of(a)
    if athlete.measurement_preference == "feet":
        distance = short(unit_helper.miles(distance_m), 2)
        gain = short(unit_helper.feet(gain_of(a)), 0)
        speed_unit, pace_unit = unit_helper.mph, "mi"
        gain_per_dist_unit = unit_helper.UnitConverter("ft/mi")
    else:
        distance = short(unit_helper.kilometers(distance_m), 2)
        gain = short(unit_helper.meters(gain_of(a)), 0)
        speed_unit, pace_unit = unit_helper.kph, "km"
        gain_per_dist_unit = unit_helper.UnitConverter("m/km")

    # Strava gives the moving speed; the elapsed one needs an elapsed time.
    # Each is shown on its own, "-" when it can't be computed: a pace
    # needs a speed above 0.
    moving = speed_of(a)
    elapsed = distance_m / elapsed_time if elapsed_time.magnitude > 0 else None

    def as_speed(v):
        return short(speed_unit(v), 2) if v is not None else "-"

    def as_pace(v):
        if v is None or v.magnitude <= 0:
            return "-"
        return _pace_str(60 / speed_unit(v).magnitude, pace_unit)

    speed_moving = as_speed(moving)
    speed_elapsed = as_speed(elapsed)
    if is_ride(a):
        speed, elapsed_speed = speed_moving, speed_elapsed
    else:
        speed, elapsed_speed = as_pace(moving), as_pace(elapsed)
    gain_per_dist = (short(gain_per_dist_unit(gain_of(a) / distance_m), 1)
                     if distance_m.magnitude > 0 else "-")

    date = a.start_date_local.strftime(athlete.date_preference or "%a, %d %b %Y")
    weekday = calendar.day_name[a.start_date_local.weekday()]

    workout_type = ""
    if activity_type(a) == "Run":
        workout_type = ["", "Race", "Long Run", "Workout"][int(a.workout_type or 0)]

    garmin_link = ""
    if a.external_id:
        if a.external_id.startswith("garmin_push_"):
            garmin_id = a.external_id.split("_")[2]
            garmin_link = f"https://connect.garmin.com/modern/activity/{garmin_id}"

    return {
            'id' : a.id,
            'link' : url_for("query.show_activity", id=a.id),
            'strava_link' : f"https://www.strava.com/activities/{a.id}",
            'garmin_link' : garmin_link,
            'name' : a.name,
            'type' : activity_type(a),
            'is_ride' : is_ride(a),
            'workout_type' : workout_type,
            'date' : date,
            'weekday' : weekday,
            'distance' : distance,
            'gain' : gain,
            'elapsed_time' : _duration_str(a.elapsed_time),
            'moving_time' : _duration_str(a.moving_time),
            'speed' : speed,
            'elapsed_speed' : elapsed_speed,
            'speed_moving' : speed_moving,
            'speed_elapsed' : speed_elapsed,
            'gain_per_dist' : gain_per_dist,
            # without a distance, pace, speed and gain per distance mean nothing
            'has_distance' : distance_m.magnitude > 0,
            'start_latlng' : [a.start_latlng.lat, a.start_latlng.lon] if a.start_latlng else None,
            'polyline' : a.map.polyline or a.map.summary_polyline
        }

@bp.route("/logout", methods=["POST"])
def logout():
    # an empty session is deleted from the server store, and the browser
    # is told to drop the cookie. POST only, so other sites can't log
    # users out (the cookie is SameSite=Lax).
    # A background job stops too, and the token kept for it is deleted.
    if session.get('athlete_id') is not None:
        jobs.cancel(current_app.instance_path, session['athlete_id'])
    session.clear()
    return redirect("/", code=303)

@bp.route("/login")
def show_login():
    page = local_page(request.args.get('page'))
    return strava_login(page=page, ask=request.args.get('ask') == "1")

@bp.route("/sync")
def show_sync():
    try:
        client, athlete = create_context()
        return render_template(
                               "query/sync.html", a=athlete,
                               batch_size=batch_size_of(athlete), max_batch_size=MAX_SYNC_COUNT)
    except (NoToken, AccessUnauthorized):
        return strava_login(page="/sync")

# the sync page was called settings before
@bp.route("/settings")
def show_settings():
    return redirect(url_for("query.show_sync"), code=301)

def detailed_activity_file(athlete, id):
    athlete_dir = os.path.join(current_app.instance_path, "athletes", str(athlete.id))
    return os.path.join(athlete_dir, "activities", "detailed", f"{id}.json")

def load_cached_detailed_activity(athlete, id):
    """ the detailed activity if it was fetched before, else None """
    filename = detailed_activity_file(athlete, id)
    if not os.path.isfile(filename):
        return None
    with open(filename, "r") as f:
        return stravalib.model.DetailedActivity.model_validate(json.load(f))

def load_detailed_activity(client, athlete, id):
    activity = load_cached_detailed_activity(athlete, id)
    if activity is None:
        filename = detailed_activity_file(athlete, id)
        make_dirs(os.path.dirname(filename))
        activity = client.get_activity(id)
        with open(filename, "w") as f:
            f.write(activity.model_dump_json())

    return activity

@bp.route("/activity")
def show_activity():
    id = request.args.get('id')
    if not is_activity_id(id):
        return render_template("404.html", object="activity"), 404
    try:
        client, athlete = create_context()

        # photos and streams are fetched by /api/get_photos when the page loads them
        activity = load_detailed_activity(client, athlete, id)
        if is_hidden(activity):
            return render_template("404.html", object="activity"), 404

        return render_template(
                               "query/activity.html", a=activity_dict(athlete, activity),
                               unit_dist="mi" if athlete.measurement_preference == "feet" else "km")

    except (NoToken, AccessUnauthorized):
        return strava_login(page=url_for("query.show_activity", id=id))
    except ObjectNotFound:
        return render_template("404.html", object="activity"), 404

def activity_values(a):
    """ the values of one activity that the stats compare: distance, time
        and gain, and the rates that need a distance or time """
    dist, time, gain = distance_of(a), elapsed_of(a), gain_of(a)
    values = {'dist': dist, 'time': time, 'elevation': gain}
    if dist.magnitude > 0:
        values['gain_per_dist'] = gain / dist
        if time.magnitude > 0:
            values['speed'] = dist / time
            values['pace'] = time / dist
    return values

def _rank(metric, value):
    """ orders values from least to most: for pace, a lower value is
        faster, so the maximum is the fastest pace, as for speed """
    return -value.magnitude if metric == "pace" else value.magnitude

def calc_stats(athlete, activities):
    stats = {}
    subs = ["total", "per_activity", "per_time", "per_dist"]
    metrics = ["dist", "time", "elevation"]

    if athlete.measurement_preference != "feet":
        units_used = {
            #'dist': unit_helper.kilometers, # km results in 0 per_dist stats, reason unknown
            'dist': unit_helper.meters,
            'time' : unit_helper.seconds,
            'elevation': unit_helper.meters
        }
    else:
        units_used = {
            'dist': unit_helper.miles,
            'time' : unit_helper.seconds,
            'elevation' : unit_helper.feet
        }

    count = len(activities)

    for sub in subs:
        stats[sub] = {}
        for m in metrics:
            stats[sub][m] = units_used[m](0.0)

    stats_total = stats['total']
    # the lowest and highest value of each metric, with the activity it
    # comes from
    minimum = {}
    maximum = {}
    # sums and counts of the rates: not every activity has them
    rate_sums = {}
    rate_counts = {}
    for a in activities:
        for m, value in activity_values(a).items():
            if m in metrics:
                stats_total[m] += value
            else:
                rate_sums[m] = rate_sums[m] + value if m in rate_sums else value
                rate_counts[m] = rate_counts.get(m, 0) + 1
            rank = _rank(m, value)
            if m not in minimum or rank < _rank(m, minimum[m][0]):
                minimum[m] = (value, a)
            if m not in maximum or rank > _rank(m, maximum[m][0]):
                maximum[m] = (value, a)
    stats['minimum'] = {m: value for m, (value, a) in minimum.items()}
    stats['maximum'] = {m: value for m, (value, a) in maximum.items()}
    stats['minimum_of'] = {m: a for m, (value, a) in minimum.items()}
    stats['maximum_of'] = {m: a for m, (value, a) in maximum.items()}

    stats_count = stats['per_activity']
    for m in metrics:
        stats_count[m] = stats_total[m] / count
    for m in rate_sums:
        stats_count[m] = rate_sums[m] / rate_counts[m]

    # Speed needs elapsed time. Pace and gain per distance need a nonzero
    # distance, which some searches (e.g. strength workouts) don't have.
    if stats_total['time'].magnitude > 0:
        stats_time = stats['per_time']
        for m in metrics:
            stats_time[m] = stats_total[m] / stats_total['time']
    else:
        stats['per_time'] = None

    if stats_total['dist'].magnitude > 0:
        stats_dist = stats['per_dist']
        for m in metrics:
            stats_dist[m] = stats_total[m] / stats_total['dist']
    else:
        stats['per_dist'] = None

    stats['count'] = count

    return stats

def _seconds_to_timestr(seconds):
    seconds = int(unit_helper.seconds(seconds).magnitude)
    h = int(seconds / 3600)
    m = int(seconds / 60 % 60)
    s = int(seconds % 60)
    return f"{h}:{m:02d}:{s:02d}"

def stats_localize(athlete, stats):

    if athlete.measurement_preference != "feet":
        ath_units = {
            'dist': unit_helper.kilometers,
            'time' : unit_helper.seconds,
            'elevation': unit_helper.meters,
            'speed': unit_helper.kph,
            'pace': unit_helper.UnitConverter("min/km"),
            'gain_per_dist': unit_helper.UnitConverter("m/km"),
            'pace_unit': "km"
        }
    else:
        ath_units = {
            'dist': unit_helper.miles,
            'time' : unit_helper.seconds,
            'elevation' : unit_helper.feet,
            'speed': unit_helper.UnitConverter("mile/hour"), # unit_helper.mph,
            'pace': unit_helper.UnitConverter("min/mile"),
            'gain_per_dist': unit_helper.UnitConverter("ft/mi"),
            'pace_unit': "mi"
        }

    sdict = {}

    for group in ("total", "per_activity", "minimum", "maximum"):
        values = stats[group]
        sdict[group] = {
            'dist': short(ath_units['dist'](values['dist']), 2),
            'elevation': short(ath_units['elevation'](values['elevation']), 0),
            'time': _seconds_to_timestr(values['time']),
        }
        if group == "total":
            continue
        # "-" when no activity has the distance or time the rate needs
        sdict[group]['speed'] = short(ath_units['speed'](values['speed']), 2) if 'speed' in values else "-"
        sdict[group]['pace'] = (_pace_str(ath_units['pace'](values['pace']).magnitude, ath_units['pace_unit'])
                                if 'pace' in values else "-")
        sdict[group]['gain_per_dist'] = (short(ath_units['gain_per_dist'](values['gain_per_dist']), 1)
                                         if 'gain_per_dist' in values else "-")

    # the activity each lowest and highest value comes from, for links
    for group in ("minimum_of", "maximum_of"):
        sdict[group] = {m: {'link': url_for("query.show_activity", id=a.id), 'name': a.name}
                        for m, a in stats[group].items()}

    sdict_per_time = {}
    if stats['per_time'] is None:
        sdict_per_time['speed'] = "-"
    else:
        sdict_per_time['speed'] = short(ath_units['speed'](stats['per_time']['dist']), 2)
    sdict['per_time'] = sdict_per_time

    sdict_per_dist = {}
    if stats['per_dist'] is None:
        sdict_per_dist['pace'] = "-"
        sdict_per_dist['elevation'] = "-"
    else:
        sdict_per_dist['pace'] = _pace_str(ath_units['pace'](stats['per_dist']['time']).magnitude, ath_units['pace_unit'])
        sdict_per_dist['elevation'] = short(ath_units['gain_per_dist'](stats['per_dist']['elevation']), 1)
    sdict['per_dist'] = sdict_per_dist

    return sdict

@bp.route("/api/sync", methods=["POST"])
def api_sync():
    """ start fetching: {"kind": "older", "count": 100} for the next 100,
        {"kind": "older"} for all, {"kind": "newer"} for new ones, or
        {"kind": "resync"} to fetch the list again. It replaces a job
        that is running. """
    wanted = parse_sync_request(request.get_json(silent=True))
    if wanted is None:
        return json.dumps({'error' : "invalid request"}), 400
    kind, count = wanted
    try:
        client, athlete = create_context()
        if kind == "newer":
            # with nothing fetched yet, that's the first batch
            kind, count = sync.refresh_needed(athlete_path(athlete.id),
                                              batch_size_of(athlete), force=True)
        queue_job(athlete, kind, count=count, replace=True)
        return json.dumps(sync_status(athlete))
    except (NoToken, AccessUnauthorized):
        return json.dumps({'error' : "unauthorized"}), 401

@bp.route("/api/settings", methods=["POST"])
def api_settings():
    """ change the athlete's settings: {"batch_size": 100} """
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not valid_count(body.get('batch_size')):
        return json.dumps({'error' : "invalid request"}), 400
    try:
        client, athlete = create_context()
        settings = load_settings(athlete)
        settings['batch_size'] = body['batch_size']
        os.makedirs(athlete_path(athlete.id), exist_ok=True)
        jobs.write_json(os.path.join(athlete_path(athlete.id), SETTINGS_FILE), settings)
        return json.dumps({'batch_size': settings['batch_size']})
    except (NoToken, AccessUnauthorized):
        return json.dumps({'error' : "unauthorized"}), 401

@bp.route("/api/sync_cancel", methods=["POST"])
def api_sync_cancel():
    """ stop the running job, or forget the one that failed """
    try:
        client, athlete = create_context()
        jobs.cancel(current_app.instance_path, athlete.id)
        return json.dumps(sync_status(athlete))
    except (NoToken, AccessUnauthorized):
        return json.dumps({'error' : "unauthorized"}), 401

@bp.route("/api/sync_status")
def api_sync_status():
    try:
        client, athlete = create_context()
        return json.dumps(sync_status(athlete))
    except (NoToken, AccessUnauthorized):
        return json.dumps({'error' : "unauthorized"}), 401

@bp.route("/api/delete_athlete", methods=["POST"])
def api_delete_athlete():
    try:
        client, athlete = create_context()
        delete_athlete(athlete)
        return json.dumps({'success':"ok"})
    except (NoToken, AccessUnauthorized):
        return json.dumps({'error' : "unauthorized"}), 401

def filter_date(value):
    """ a day of the search filter (YYYY-MM-DD), None if empty or invalid """
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None

def map_area(mapbounds):
    """The map's bounds as (south, north, west, width) in degrees.

    Leaflet gives longitudes past ±180 when the view crosses the 180°
    meridian or shows the world more than once, so the area is kept as its
    west edge and its width eastward, not as two longitudes to compare.
    """
    south = mapbounds['_southWest']['lat']
    north = mapbounds['_northEast']['lat']
    west = mapbounds['_southWest']['lng']
    east = mapbounds['_northEast']['lng']
    return (south, north, west, east - west)


def in_map_area(area, lat, lng):
    south, north, west, width = area
    # a width of 360 or more covers every longitude
    return south <= lat <= north and (lng - west) % 360 <= width

@bp.route("/api/set_search", methods=["POST"])
def api_set_search():
    filter = request.get_json(force=True)
    try:
        client, athlete = create_context()
        job = queue_refresh(athlete)
        activities = load_activities(client, athlete, num=None)

        title_words = (filter.get('title_words') or "").strip().split()
        title_words = [w.lower() for w in title_words] 

        types = wanted_types(filter)

        # both days included: from yesterday to today is two days
        date_after = filter_date(filter.get('date_after'))
        date_before = filter_date(filter.get('date_before'))

        if athlete.measurement_preference == "feet":
            dist_unit = unit_helper.miles
            gain_unit = unit_helper.feet
        else:
            dist_unit = unit_helper.kilometers
            gain_unit = unit_helper.meters

        min_dist = dist_unit(float(filter.get('min_dist') or 0))
        max_dist = dist_unit(float(filter.get('max_dist') or 0))
        min_gain = gain_unit(float(filter.get('min_gain') or 0))
        max_gain = gain_unit(float(filter.get('max_gain') or 0))

        bounds = None
        if filter.get('within_bounds'):
            bounds = map_area(filter.get('mapbounds'))

        matched = []
        for a in activities:
            if len(title_words) > 0:
                all_found = True
                for w in title_words:
                    if not w in a.name.lower():
                        all_found = False
                        break
                if not all_found:
                    continue

            if types and activity_type(a) not in types:
                continue

            # the local day of the activity. (stravalib reads the local
            # time as UTC: it has a time zone, the filter's days don't)
            day = a.start_date_local.date()
            if date_before and day > date_before:
                continue
            if date_after and day < date_after:
                continue

            if min_dist.magnitude > 0:
                if distance_of(a) < min_dist:
                    continue

            if max_dist.magnitude > 0:
                if distance_of(a) > max_dist:
                    continue

            if min_gain.magnitude > 0:
                if gain_of(a) < min_gain:
                    continue

            if max_gain.magnitude > 0:
                if gain_of(a) > max_gain:
                    continue

            if bounds != None:
                if a.start_latlng is not None:
                    if not in_map_area(bounds, a.start_latlng.lat, a.start_latlng.lon):
                        continue
                else:
                    # some activities have no GPS, like indoor runs
                    continue

            matched.append(a)

        # activities without a distance (strength workouts, indoor runs
        # without a sensor) would lower the minimum and averages and add
        # time without distance to pace and speed: leave them out
        with_distance = [a for a in matched if distance_of(a).magnitude > 0]
        stats_localized = {}
        if len(with_distance) > 0:
            stats = calc_stats(athlete, with_distance)
            stats_localized = stats_localize(athlete, stats)
        # the page says how many were left out
        if len(with_distance) < len(matched):
            stats_localized['skipped'] = len(matched) - len(with_distance)

        results = []
        for m in matched:
            try:
                results.append(activity_dict(athlete, m))
            except AttributeError as e:
                print(f"activity_dict() failed for {m.id}")
                print(m)
                print(e)
 
        # while a job runs, the page searches again when it is done
        return(json.dumps({'results' : results, 'stats' : stats_localized,
                           'syncing' : jobs.is_active(job)}))
    except (NoToken, AccessUnauthorized):
        return json.dumps({'error' : "unauthorized"}), 401

def get_photo_location(activity, streams, photo):
    # activities without GPS (e.g. indoor) have no latlng stream
    if not streams or 'time' not in streams or 'latlng' not in streams:
        return None
    if not streams['time'].data or not streams['latlng'].data:
        return None

    # time offset:
    # total_seconds(), not .seconds: that one ignores days and is never negative
    seconds_photo = (photo.created_at - activity.start_date).total_seconds()

    # photo taken before
    if seconds_photo < 0:
        return None

    # photo taken after activity
    time_data = streams['time'].data
    if seconds_photo > time_data[-1]:
        return None

    i = bisect_left(time_data, seconds_photo)

    return streams['latlng'].data[i]

# what strava gives instead of a photo it doesn't have (any more)
PLACEHOLDER_PHOTO = "/assets/media/placeholder-photo"

def photo_image(photo, size):
    """ the url and the [width, height] of a photo's image: of the size
        asked for, else of any size strava gave. (None, None) if there is
        no image, or only strava's placeholder. """
    urls = photo.urls or {}
    key = str(size) if str(size) in urls else next(iter(urls), None)
    if key is None or PLACEHOLDER_PHOTO in urls[key]:
        return None, None
    return urls[key], (photo.sizes or {}).get(key)

def get_photos_from_activity(activity, streams, photos, get_latlng, size=None):
    photo_list = []
    for photo in photos:
        # no url: strava no longer has the picture; the pages count these
        url, dimensions = photo_image(photo, size)
        latlng = None
        if get_latlng:
            latlng = get_photo_location(activity, streams, photo)
        if not latlng and photo.location:
            # convert LatLon to list to avoid serialization issues
            latlng = [photo.location.lat, photo.location.lon]
        photo_dict = {
            'unique_id': photo.unique_id,
            'activity_id': activity.id,
            'latlng': latlng,
            'url': url,
            'size': dimensions,
            'caption' : photo.caption
        }
        photo_list.append(photo_dict)
    return photo_list

@bp.route("/api/get_photos")
def api_get_photos():
    ids = request.args.get('id')
    ids = ids.split(",")
    size = request.args.get('size')
    if size != None:
        size = int(size)
    get_latlng = (request.args.get('get_latlng') or "").lower() in ("1", "true", "yes")
    try:
        photo_list = []
        client, athlete = create_context()

        all_ids = get_saved_activity_ids(athlete)

        for id in ids:
            if not is_activity_id(id):
                continue
            if not int(id) in all_ids:
                continue

            # the saved activity says if there are photos: asking strava
            # about each activity would use up the rate limit. The summaries
            # of some older activities say 0 when there are photos; the
            # detailed activity (fetched for the activity page) is right.
            activity = load_saved_activity(athlete, id)
            if is_hidden(activity):
                continue
            detailed = load_cached_detailed_activity(athlete, id)
            if (detailed or activity).total_photo_count == 0:
                continue

            try:
                refresh_photos(client, athlete, id, size=size)
                photos = load_photos(client, athlete, id, size=size)

                streams = None
                if get_latlng and photos:
                    refresh_streams(client, athlete, id)
                    streams = load_streams(client, athlete, id)
            except stravalib.exc.Fault as e:
                if e.response is None or e.response.status_code != 429:
                    raise
                # too many requests: the photos so far, and background
                # work pauses until the limit resets
                ratelimit.Budget(current_app.instance_path).exceeded()
                return json.dumps({'error': "rate limit", 'photos': photo_list}), 429

            photo_list += get_photos_from_activity(activity, streams, photos, get_latlng, size=size)

        return json.dumps(photo_list)

    except (NoToken, AccessUnauthorized):
        return json.dumps({'error' : "unauthorized"}), 401

@bp.route("/search")
def show_search():
    try:
        client, athlete = create_context()
        # a new user's first batch starts right after login, which lands here
        queue_refresh(athlete)
        return render_template("query/search.html",
                               athlete=athlete, type_filters=TYPE_FILTERS)
    except (NoToken, AccessUnauthorized):
        return strava_login(page="/search")

@bp.route("/")
def show_index():
    try:
        client, athlete = create_context()
        return redirect("/search", code=302)
    except (NoToken, AccessUnauthorized):
        return render_template("query/connect.html", url=strava_authorize_url(page="/search"))


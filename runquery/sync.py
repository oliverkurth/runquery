"""Fetching an athlete's activity list from Strava, a batch at a time.

The fetched activities of an athlete always form one unbroken span of
time, from the newest activity back to the oldest one fetched so far.
sync.json in the athlete's directory records that span:

  newest       start time (epoch seconds) of the newest fetched activity
  oldest       start time (epoch seconds) of the oldest fetched activity
  oldest_ids   ids of the fetched activities that started at `oldest`
  reached_end  True once the oldest activity on Strava has been fetched
  checked      when Strava was last asked for newer activities
  resync_started  when a resync started (file time, in nanoseconds),
               until it has reached the end

Older activities are fetched from below `oldest`, and the state is saved
after every activity, so a fetch that was cut off resumes where it stopped.

A resync fetches the whole list again, from the newest activity, and
writes every activity file again. When it reaches the end, activity
files older than the resync are activities that Strava no longer lists:
they were deleted there, and are removed here too. Until then, the old
files stay, so searching keeps working. Whatever fetch reaches the end
does that, so a resync that was cancelled or failed is finished by the
next "load more".

These functions take the athlete's directory instead of using the flask
app, so they can also run outside a request.
"""

import glob
import json
import os
import shutil
import time
from datetime import datetime, timezone


STATE_FILE = "sync.json"

# the marker that older versions wrote when a sync had finished
LEGACY_COMPLETE = "COMPLETE"


def empty_state():
    return {
        'newest': None,
        'oldest': None,
        'oldest_ids': [],
        'reached_end': False,
        'checked': 0,
        'resync_started': None,
    }


def activities_dir(athlete_dir):
    return os.path.join(athlete_dir, "activities")


def load_state(athlete_dir):
    try:
        with open(os.path.join(athlete_dir, STATE_FILE), "r") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return state_from_cache(athlete_dir)
    state = empty_state()
    state.update(saved)
    return state


def save_state(athlete_dir, state):
    os.makedirs(athlete_dir, exist_ok=True)
    fname = os.path.join(athlete_dir, STATE_FILE)
    # write a new file and rename it, so the state is never half written
    with open(f"{fname}.tmp", "w") as f:
        json.dump(state, f)
    os.replace(f"{fname}.tmp", fname)
    try:
        os.remove(os.path.join(activities_dir(athlete_dir), LEGACY_COMPLETE))
    except FileNotFoundError:
        pass


def state_from_cache(athlete_dir):
    """ the state of a cache that has no sync.json yet. Older versions
        fetched the activities in one go, and wrote the COMPLETE marker with
        a timestamp once that had finished; but with DEBUG_MODE that stopped
        after 200, so the marker doesn't say that all of them are here.
        A "load more" finds out, with one request. """
    state = empty_state()
    adir = activities_dir(athlete_dir)
    for fname in glob.glob(os.path.join(adir, "*.json")):
        try:
            with open(fname, "r") as f:
                d = json.load(f)
            add_to_span(state, d['id'], epoch(datetime.fromisoformat(d['start_date'])))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    try:
        with open(os.path.join(adir, LEGACY_COMPLETE), "r") as f:
            state['checked'] = int(f.read() or 0)
    except (OSError, ValueError):
        pass
    return state


def epoch(start_date):
    return int(start_date.timestamp())


def from_epoch(seconds):
    return datetime.fromtimestamp(seconds, tz=timezone.utc)


def add_to_span(state, activity_id, start):
    if state['newest'] is None or start > state['newest']:
        state['newest'] = start
    if state['oldest'] is None or start < state['oldest']:
        state['oldest'] = start
        state['oldest_ids'] = [activity_id]
    elif start == state['oldest'] and activity_id not in state['oldest_ids']:
        state['oldest_ids'].append(activity_id)


def save_activity(athlete_dir, activity):
    adir = activities_dir(athlete_dir)
    os.makedirs(adir, exist_ok=True)
    with open(os.path.join(adir, f"{activity.id}.json"), "w") as f:
        f.write(activity.model_dump_json())


def overlap(state):
    """ how many activities fetch_older() asks for again, beyond its count """
    return len(state['oldest_ids']) if state['oldest'] is not None else 0


def fetch_older(client, athlete_dir, count=None):
    """ fetch up to `count` activities older than the oldest one fetched so
        far, or all of them if count is None. With nothing fetched yet, this
        fetches the newest ones. Returns how many activities were saved. """
    state = load_state(athlete_dir)
    # stravalib takes a limit of 0 as no limit
    if state['reached_end'] or (count is not None and count < 1):
        return 0

    before = None
    limit = count
    skip = set(state['oldest_ids'])
    if state['oldest'] is None:
        state['checked'] = int(time.time())
    else:
        # "before" excludes activities that started in the same second as the
        # oldest one, and some of those may not be fetched yet: ask from one
        # second later, and skip the ones already here
        before = from_epoch(state['oldest'] + 1)
        if limit is not None:
            limit += len(skip)

    seen = 0
    saved = 0
    # without "after", strava lists the activities newest first
    for activity in client.get_activities(before=before, limit=limit):
        seen += 1
        if activity.id in skip:
            continue
        save_activity(athlete_dir, activity)
        add_to_span(state, activity.id, epoch(activity.start_date))
        save_state(athlete_dir, state)
        saved += 1

    if limit is None or seen < limit:
        state['reached_end'] = True
        if state['resync_started'] is not None:
            remove_unlisted(athlete_dir, state['resync_started'])
            state['resync_started'] = None
    save_state(athlete_dir, state)
    print(f"fetched {saved} older activities, reached end: {state['reached_end']}")
    return saved


def fetch_newer(client, athlete_dir):
    """ fetch the activities that started since the newest one fetched.
        Returns how many of them weren't there before. """
    state = load_state(athlete_dir)
    if state['newest'] is None:
        if not state['reached_end']:
            # nothing fetched yet: that's fetch_older()'s job, in batches
            return 0
        # the athlete had no activities: anything there now is new
        save_state(athlete_dir, empty_state())
        return fetch_older(client, athlete_dir, count=None)

    # one second earlier, so activities that started in the same second as
    # the newest one aren't missed: those already here are saved again
    after = from_epoch(state['newest'] - 1)
    newest = state['newest']
    saved = 0
    for activity in client.get_activities(after=after):
        if not os.path.exists(os.path.join(activities_dir(athlete_dir), f"{activity.id}.json")):
            saved += 1
        save_activity(athlete_dir, activity)
        newest = max(newest, epoch(activity.start_date))

    # only moved on once everything is saved: a fetch that is cut off
    # starts again from the same point
    state = load_state(athlete_dir)
    state['newest'] = newest
    state['checked'] = int(time.time())
    save_state(athlete_dir, state)
    print(f"fetched {saved} newer activities")
    return saved


def refresh_needed(athlete_dir, batch_size, force=False, max_age=3600):
    """ what a search should fetch: the first batch if nothing has been
        fetched yet, otherwise new activities, at most every `max_age`
        seconds unless forced. Returns (kind, count) or None. """
    state = load_state(athlete_dir)
    if state['newest'] is None and not state['reached_end']:
        return ("older", batch_size)
    if force or time.time() - state['checked'] >= max_age:
        return ("newer", None)
    return None


def refresh(client, athlete_dir, batch_size, force=False, max_age=3600):
    """ fetch what refresh_needed() says, right away """
    needed = refresh_needed(athlete_dir, batch_size, force=force, max_age=max_age)
    if needed is None:
        print(f"{athlete_dir}: last refresh was less than {max_age} seconds ago")
        return 0
    kind, count = needed
    if kind == "older":
        return fetch_older(client, athlete_dir, count=count)
    return fetch_newer(client, athlete_dir)


def reset(athlete_dir):
    """ start a resync: forget what was fetched, so the list is fetched
        again from the newest activity, to pick up changes made on strava.
        The cached details are dropped too, they are fetched again when
        viewed. """
    state = empty_state()
    state['resync_started'] = next_tick(athlete_dir)
    save_state(athlete_dir, state)
    shutil.rmtree(os.path.join(activities_dir(athlete_dir), "detailed"), ignore_errors=True)


def file_clock(athlete_dir):
    """ the time a file written now gets. The file system's clock can lag
        behind time.time() by a few milliseconds, so files written after
        time.time() might seem older. """
    os.makedirs(athlete_dir, exist_ok=True)
    marker = os.path.join(athlete_dir, "clock")
    with open(marker, "w"):
        pass
    now = os.stat(marker).st_mtime_ns
    os.remove(marker)
    return now


def next_tick(athlete_dir):
    """ a file time after that of every file written so far: files written
        from now on get it or a later one. The file clock ticks in steps
        of a few milliseconds (seconds on some file systems), so wait for
        its next step. """
    first = file_clock(athlete_dir)
    while True:
        now = file_clock(athlete_dir)
        if now > first:
            return now
        time.sleep(0.001)


def remove_unlisted(athlete_dir, since):
    """ remove the activities that were not fetched again since `since`,
        with their cached photos, streams and details """
    adir = activities_dir(athlete_dir)
    removed = 0
    for fname in glob.glob(os.path.join(adir, "*.json")):
        try:
            if os.stat(fname).st_mtime_ns >= since:
                continue
        except FileNotFoundError:
            continue
        activity_id = os.path.basename(fname)[:-len(".json")]
        if not activity_id.isdigit():
            continue
        os.remove(fname)
        shutil.rmtree(os.path.join(adir, activity_id), ignore_errors=True)
        try:
            os.remove(os.path.join(adir, "detailed", f"{activity_id}.json"))
        except FileNotFoundError:
            pass
        removed += 1
    print(f"{athlete_dir}: removed {removed} activities deleted on strava")
    return removed


def resync(client, athlete_dir, count=None):
    """ reset(), and fetch `count` activities, or all of them """
    reset(athlete_dir)
    return fetch_older(client, athlete_dir, count=count)

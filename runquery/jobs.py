"""Background jobs that fetch activity lists from Strava.

Each athlete has at most one job, in job.json in the athlete's directory:

  kind       "older": `count` activities older than those fetched
                      (the newest ones if nothing was fetched yet),
                      or all of them if count is None
             "newer": the activities since the newest one fetched
             "resync": fetch the whole list again from the newest one
  count      how many, or None for all
  done       how many were fetched so far
  started    whether the job has run a step (resync resets the state then)
  queued_at  when it was queued
  error      why it stopped, or None while it runs
  failed_at  when it stopped, if it failed

A job runs outside any request, so it can't use the session: while one is
queued, the athlete's Strava token is kept in token.json (mode 0600). It is
deleted when the job ends, fails or is cancelled. Renewing a token may make
the older refresh token invalid, so if the worker has renewed it, it is
kept until the athlete's session has taken it over.

One worker thread runs the jobs, a page of activities at a time, taking
turns between athletes, and pausing when its share of Strava's rate
limits is used up (see ratelimit.py). A lock file makes sure only one process runs it,
when the app runs in several processes.

The job and token of an athlete are only changed while holding the
athlete's lock, so a request that cancels a job or deletes the athlete's
data doesn't run into the middle of a step.
"""

import contextlib
import fcntl
import json
import os
import threading
import time
import traceback

from stravalib.exc import AccessUnauthorized, Fault

from . import ratelimit, sync


# most activities Strava lists in one request
PAGE_SIZE = 200

JOB_FILE = "job.json"
TOKEN_FILE = "token.json"
KINDS = ("older", "newer", "resync")

# renew the access token when it expires within this many seconds
TOKEN_MARGIN = 300


def athlete_dir(instance_path, athlete_id):
    return os.path.join(instance_path, "athletes", str(int(athlete_id)))


@contextlib.contextmanager
def athlete_lock(instance_path, athlete_id):
    """ held while changing an athlete's job, token or cached data. The lock
        files live outside the athlete's directory, so they survive its
        deletion. """
    lock_dir = os.path.join(instance_path, "locks")
    os.makedirs(lock_dir, exist_ok=True)
    with open(os.path.join(lock_dir, f"{int(athlete_id)}.lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _write_json(fname, data, mode=0o644):
    """ write a new file and rename it, so readers never see half of it """
    tmp = f"{fname}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    os.fchmod(fd, mode)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, fname)


def _read_json(fname):
    try:
        with open(fname, "r") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _remove(fname):
    try:
        os.remove(fname)
    except FileNotFoundError:
        pass


# --- token ---------------------------------------------------------------------

def load_token(adir):
    return _read_json(os.path.join(adir, TOKEN_FILE))


def save_token(adir, token):
    os.makedirs(adir, exist_ok=True)
    keep = {k: token[k] for k in ('access_token', 'refresh_token', 'expires_at')}
    _write_json(os.path.join(adir, TOKEN_FILE), keep, mode=0o600)


def delete_token(adir):
    _remove(os.path.join(adir, TOKEN_FILE))


# --- jobs ----------------------------------------------------------------------

def load_job(adir):
    return _read_json(os.path.join(adir, JOB_FILE))


def save_job(adir, job):
    os.makedirs(adir, exist_ok=True)
    _write_json(os.path.join(adir, JOB_FILE), job)


def is_active(job):
    return job is not None and not job.get('error')


def enqueue(instance_path, athlete_id, kind, token, count=None, replace=False):
    """ queue a job for the athlete, and return the athlete's job. A job that
        is still running is kept unless `replace` is set; it gets the newer
        token, though. """
    if kind not in KINDS:
        raise ValueError(f"unknown job kind {kind}")
    adir = athlete_dir(instance_path, athlete_id)
    with athlete_lock(instance_path, athlete_id):
        job = load_job(adir)
        save_token(adir, token)
        if is_active(job) and not replace:
            return job
        job = {
            'kind': kind,
            'count': count,
            'done': 0,
            'started': False,
            'queued_at': time.time(),
            'error': None,
        }
        save_job(adir, job)
    wake()
    return job


def cancel(instance_path, athlete_id):
    """ drop the athlete's job and token """
    adir = athlete_dir(instance_path, athlete_id)
    with athlete_lock(instance_path, athlete_id):
        _remove(os.path.join(adir, JOB_FILE))
        delete_token(adir)


def run_step(client, adir, job):
    """ run one step of the job: one page of activities. Updates the job,
        and returns True when it has finished. """
    kind = job['kind']
    if kind == "newer":
        job['started'] = True
        job['done'] += sync.fetch_newer(client, adir)
        return True

    if kind == "resync" and not job['started']:
        sync.reset(adir)
    job['started'] = True

    # one request: a page holds the activities asked for again, too
    count = max(1, PAGE_SIZE - sync.overlap(sync.load_state(adir)))
    if job['count'] is not None:
        count = min(count, job['count'] - job['done'])

    saved = sync.fetch_older(client, adir, count)
    job['done'] += saved

    if sync.load_state(adir)['reached_end']:
        return True
    if job['count'] is not None and job['done'] >= job['count']:
        return True
    # nothing new, but not at the end either: don't ask again and again
    return saved == 0


# --- worker --------------------------------------------------------------------

_wakeup = threading.Event()


def wake():
    """ tell the worker in this process that there is work """
    _wakeup.set()


class Worker:
    """ runs the queued jobs. make_client(access_token) returns a Strava
        client, renew_token(refresh_token) a new token. """

    def __init__(self, instance_path, make_client, renew_token, budget=None,
                 idle_wait=5, lock_wait=30):
        self.instance_path = instance_path
        self.make_client = make_client
        self.renew_token = renew_token
        self.budget = budget or ratelimit.Budget(instance_path)
        self.idle_wait = idle_wait
        self.lock_wait = lock_wait
        self.paused = False

    def pending(self):
        """ the athletes with a job to run, longest waiting first """
        found = []
        root = os.path.join(self.instance_path, "athletes")
        try:
            names = os.listdir(root)
        except FileNotFoundError:
            return []
        for name in names:
            if not name.isdigit():
                continue
            job = load_job(os.path.join(root, name))
            if is_active(job):
                found.append((job.get('queued_at', 0), int(name)))
        return [athlete_id for _, athlete_id in sorted(found)]

    def run_once(self):
        """ one step of every pending job; returns whether there are more
            to run right away: False when there are none, or when the
            worker has to pause for the rate limits """
        ids = self.pending()
        for athlete_id in ids:
            if not self.may_go_on():
                return False
            self.step(athlete_id)
        return bool(ids) and self.may_go_on()

    def may_go_on(self):
        wait = self.budget.wait()
        if wait > 0:
            if not self.paused:
                print(f"sync worker pausing for the rate limits, {int(wait)} seconds")
            self.paused = True
            return False
        self.paused = False
        return True

    def run_all(self):
        """ run until no job is left (for tests and scripts) """
        while self.run_once():
            pass

    def step(self, athlete_id):
        adir = athlete_dir(self.instance_path, athlete_id)
        with athlete_lock(self.instance_path, athlete_id):
            # it may have been cancelled, or the athlete's data deleted
            job = load_job(adir)
            if not is_active(job):
                return
            try:
                token = self.fresh_token(adir, job)
                finished = run_step(self.make_client(token['access_token']), adir, job)
            except AccessUnauthorized:
                self.fail(adir, job, "unauthorized")
                return
            except Fault as e:
                if e.response is None or e.response.status_code != 429:
                    traceback.print_exc()
                    self.fail(adir, job, str(e))
                    return
                # too many requests: the job goes on when the limit resets
                wait = self.budget.exceeded()
                print(f"rate limit exceeded, pausing for {int(wait)} seconds")
                save_job(adir, job)
                return
            except Exception as e:
                traceback.print_exc()
                self.fail(adir, job, str(e) or type(e).__name__)
                return

            if finished:
                print(f"athlete {athlete_id}: {job['kind']} job done, {job['done']} activities")
                _remove(os.path.join(adir, JOB_FILE))
                self.drop_token(adir, job)
            else:
                save_job(adir, job)

    def fresh_token(self, adir, job):
        token = load_token(adir)
        if token is None:
            raise AccessUnauthorized("no token")
        if token['expires_at'] < time.time() + TOKEN_MARGIN:
            token = self.renew_token(token['refresh_token'])
            save_token(adir, token)
            job['renewed'] = True
        return token

    def drop_token(self, adir, job):
        # a renewed token stays until the session has taken it
        if not job.get('renewed'):
            delete_token(adir)

    def fail(self, adir, job, error):
        print(f"{adir}: {job['kind']} job failed: {error}")
        job['error'] = error
        job['failed_at'] = time.time()
        save_job(adir, job)
        if error == "unauthorized":
            delete_token(adir)
        else:
            self.drop_token(adir, job)

    def run(self):
        """ the worker thread: wait for the worker lock, then run jobs """
        os.makedirs(self.instance_path, exist_ok=True)
        lock = open(os.path.join(self.instance_path, "worker.lock"), "a")
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # another process runs the worker; take over if it goes away
                time.sleep(self.lock_wait)
        print(f"sync worker running in process {os.getpid()}")
        while True:
            try:
                busy = self.run_once()
            except Exception:
                traceback.print_exc()
                busy = False
            if not busy:
                _wakeup.wait(self.idle_wait)
                _wakeup.clear()


_thread = None
_thread_lock = threading.Lock()


def start_worker(worker):
    """ start the worker thread in this process, unless it is running """
    global _thread
    with _thread_lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=worker.run, name="sync-worker", daemon=True)
            _thread.start()

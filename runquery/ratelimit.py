"""Keeping background fetching within Strava's rate limits.

Strava limits requests for the whole app, all users together: a number
per 15 minutes, and a number per day. The 15-minute windows start at :00,
:15, :30 and :45, the day at midnight UTC. Every response says how much of
each is used, in its headers.

Every Strava client of the app reports those headers here (see record()),
and they are kept in ratelimit.json in the instance directory, so all
processes of the app share them. The background worker asks wait() before
each request, and pauses when its share is used up: it leaves a reserve
of each limit for what users do in the app, like viewing an activity.

A 429 response (limit exceeded) pauses background work until the window
resets.

stravalib's own limiter would sleep in the middle of a request when a
limit is reached, up to the end of the day; this one never sleeps.
"""

import json
import os
import tempfile
import time

from stravalib.util.limiter import get_rates_from_response_headers


STATE_FILE = "ratelimit.json"

# the part of each limit that background work leaves to users
SHORT_RESERVE = 0.3
LONG_RESERVE = 0.2

QUARTER = 15 * 60
DAY = 24 * 3600


def quarter_start(now):
    return now - now % QUARTER


def day_start(now):
    return now - now % DAY


class Budget:
    def __init__(self, instance_path, clock=time.time):
        self.fname = os.path.join(instance_path, STATE_FILE)
        self.clock = clock

    def load(self):
        try:
            with open(self.fname, "r") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save(self, state):
        # a temp file of its own for each save: threads of one process
        # (requests, the sync worker) may save at the same time
        dirname = os.path.dirname(self.fname)
        os.makedirs(dirname, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dirname, prefix=f"{STATE_FILE}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(state, f)
            os.replace(tmp, self.fname)
        except BaseException:
            os.unlink(tmp)
            raise

    def record(self, headers, method):
        """ the rate_limiter for stravalib clients: called with the headers
            of every response """
        rates = get_rates_from_response_headers(headers, method)
        if rates is None:
            return
        state = self.load()
        state.update({
            'short_usage': rates.short_usage,
            'short_limit': rates.short_limit,
            'long_usage': rates.long_usage,
            'long_limit': rates.long_limit,
            'at': self.clock(),
        })
        self.save(state)

    def exceeded(self):
        """ Strava answered 429: nothing until the next window, or the next
            day if the daily limit is used up """
        now = self.clock()
        state = self.load()
        usage = self.usage(state, now)
        if usage and usage['long_usage'] >= usage['long_limit']:
            until = day_start(now) + DAY
        else:
            until = quarter_start(now) + QUARTER
        state['blocked_until'] = until
        self.save(state)
        return until - now

    def usage(self, state, now):
        """ the usage in the current windows, or None if unknown """
        if 'at' not in state:
            return None
        at = state['at']
        return {
            'short_usage': state['short_usage'] if at >= quarter_start(now) else 0,
            'short_limit': state['short_limit'],
            'long_usage': state['long_usage'] if at >= day_start(now) else 0,
            'long_limit': state['long_limit'],
        }

    def wait(self):
        """ how many seconds background work should wait before its next
            request; 0 when it may go on """
        now = self.clock()
        state = self.load()
        blocked_until = state.get('blocked_until', 0)
        if blocked_until > now:
            return blocked_until - now
        usage = self.usage(state, now)
        if usage is None:
            return 0
        if usage['long_usage'] >= usage['long_limit'] * (1 - LONG_RESERVE):
            return day_start(now) + DAY - now
        if usage['short_usage'] >= usage['short_limit'] * (1 - SHORT_RESERVE):
            return quarter_start(now) + QUARTER - now
        return 0

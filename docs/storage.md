# Storage: JSON files or SQLite?

Decision (December 2026): keep the JSON files. Revisit if one of the
triggers at the end applies.

## How data is stored now

Each athlete has a directory under `$INSTANCE_DIR/athletes/<id>/`:

- `activities/<id>.json`: one summary activity per file
- `activities/<id>/`: streams and photos of that activity
- `sync.json`: what has been fetched (newest, oldest, reached the end, ...)
- `job.json`, `token.json`: the background fetch job and its token
- `settings.json`, `athlete.json`

A search reads all activity files of the athlete and filters them in Python.

## Speed

Measured with an account of about 500 activities (12 MB on disk):

- reading and parsing all activity JSON files: 8 ms
- building the stravalib `SummaryActivity` objects: 3 ms

Ten years of daily activities, about 4,000 files, would still take well
under 0.1 s. A search spends its time in the network and in drawing the
map, not in reading files.

SQLite could filter on date, type, distance and gain in the query. The
title-word and map-area filters look into the activity's name and route, so
Python would still check those for each activity. The gain would only show
at tens of thousands of activities per user.

## Where SQLite would help: consistency

- **Transactions.** `sync.json`, the activity files and `job.json` are
  written separately. Much of the care in `sync.py` (saving the state after
  each activity, the overlap when fetching older activities) is about
  surviving a crash between those writes. SQLite could update them together.
- **Simpler bookkeeping.** Removing activities deleted on Strava after a
  full reload could be one `DELETE` of rows not seen since the reload
  started, instead of comparing file mtimes. That would also remove the
  file-clock workaround (`file_clock`, `next_tick`). Counts and the oldest
  and newest dates would be simple queries.
- **Fewer files** in the volume; a backup is one file.

## Costs

- A sizeable rewrite of `sync.py`, `jobs.py` and the storage code in
  `query.py`, plus a migration of existing data.
- The background worker and the web requests would share one database file.
  That works in WAL mode, but locking and busy timeouts are new things to
  get right.
- Streams and photos don't fit tables well; they would likely stay JSON,
  in a column or as files.

## When to revisit

- Bugs in the consistency code of the sync (state and files out of step).
- Users with very large histories, where searches get noticeably slow.
- Features that need queries across activities (statistics, totals per
  year) beyond the current filters.

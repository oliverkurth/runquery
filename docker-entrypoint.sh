#!/bin/sh
set -e

# Use FLASK_SECRET_KEY from the environment if given; otherwise generate one
# once and keep it in the data volume, so sessions survive restarts.
if [ -z "$FLASK_SECRET_KEY" ]; then
    key_file="$INSTANCE_DIR/secret_key"
    if [ ! -s "$key_file" ]; then
        (umask 077 && python -c 'import secrets; print(secrets.token_hex(32))' > "$key_file")
    fi
    FLASK_SECRET_KEY=$(cat "$key_file")
    export FLASK_SECRET_KEY
fi

# One worker process with threads: the background worker that fetches
# activities from Strava runs as a thread in it. (More processes would
# work too: a lock file lets only one of them run the fetching.)
exec gunicorn \
    --bind "0.0.0.0:${PORT}" \
    --workers 1 \
    --threads 8 \
    --no-control-socket \
    --forwarded-allow-ips "*" \
    --access-logfile - \
    "$@" \
    "runquery:create_app()"

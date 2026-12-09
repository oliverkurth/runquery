import os
from flask import Flask
from flask_session import Session
from cachelib.file import FileSystemCache
from werkzeug.middleware.proxy_fix import ProxyFix
from . import query

def create_app(test_config=None):
    # create and configure the app
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ['FLASK_SECRET_KEY']
    )

    # don't send the session cookie with cross-site POSTs or subrequests,
    # so other sites can't trigger actions as the logged-in user (CSRF)
    app.config['SESSION_COOKIE_SAMESITE'] = "Lax"

    # the session cookie holds the session id, which gives access to the
    # strava tokens: when served over https, set SESSION_COOKIE_SECURE=true
    # so browsers never send it over plain http
    if os.environ.get('SESSION_COOKIE_SECURE', "").lower() in ("1", "true", "yes"):
        app.config['SESSION_COOKIE_SECURE'] = True

    if 'SERVER_NAME' in os.environ:
        app.config['SERVER_NAME'] = os.environ['SERVER_NAME']

    # behind a reverse proxy, take the client's address, scheme and host
    # from the X-Forwarded headers the proxies set: the URL Strava sends
    # users back to after login is built from them
    proxy_count = int(os.environ.get('PROXY_COUNT', "0"))
    if proxy_count < 0:
        raise ValueError("PROXY_COUNT must be 0 or more")
    if proxy_count > 0:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_count, x_proto=proxy_count,
                                x_host=proxy_count, x_port=proxy_count, x_prefix=proxy_count)

    # how many activities a batch fetches: the first sync of a new user,
    # and each "load more"
    app.config['SYNC_BATCH_SIZE'] = int(os.environ.get('SYNC_BATCH_SIZE', "100"))
    if app.config['SYNC_BATCH_SIZE'] < 1:
        raise ValueError("SYNC_BATCH_SIZE must be at least 1")

    if test_config is None:
        # load the instance config, if it exists, when not testing
        app.config.from_pyfile("config.py", silent=True)
    else:
        # load the test config if passed in
        app.config.from_mapping(test_config)

    if 'INSTANCE_DIR' in os.environ:
        app.instance_path = os.environ['INSTANCE_DIR']

    # ensure the instance folder exists
    try:
        os.makedirs(app.instance_path)
    except OSError:
        pass

    print(f"instance dir is {app.instance_path}")

    init_sessions(app)

    app.register_blueprint(query.bp)

    # for the container's health check
    @app.route("/healthz")
    def healthz():
        return "ok"

    return app

def init_sessions(app):
    """ keep session data (strava tokens, oauth state) in files on the
        server; the cookie only carries a random session id """
    session_dir = os.path.join(app.instance_path, "sessions")
    os.makedirs(session_dir, mode=0o700, exist_ok=True)
    # the sessions hold strava tokens: keep the directory private
    if os.stat(session_dir).st_uid == os.getuid():
        os.chmod(session_dir, 0o700)
    else:
        print(f"warning: {session_dir} belongs to another user, sessions may fail")

    app.config['SESSION_TYPE'] = "cachelib"
    app.config['SESSION_CACHELIB'] = FileSystemCache(session_dir, mode=0o600)
    # like flask's default cookie session: forget the session when the
    # browser closes. Stored sessions expire after PERMANENT_SESSION_LIFETIME.
    app.config['SESSION_PERMANENT'] = False
    Session(app)

app = create_app()


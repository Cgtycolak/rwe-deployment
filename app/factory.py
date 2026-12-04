import os
import pytz
import logging
from datetime import timedelta
from flask import Flask, render_template, request
from flask_session import Session
from dotenv import load_dotenv
import pandas as pd
from .database.config import init_db, db

# Opt in to pandas 3 behaviour where available (pandas 2.1+)
try:
    pd.set_option('future.no_silent_downcasting', True)
except pd._config.config.OptionError:
    pass

def _normalise_db_url(url):
    """Pin the connection URL to the driver this project actually installs.

    The same database gets written three ways depending on where the URL comes
    from: Render hands out `postgresql+psycopg://` (psycopg 3), older tooling
    still emits the legacy `postgres://`, and local .env files use plain
    `postgresql://`. Only psycopg2 is in requirements — and the bulk-insert path
    in the hydro scripts imports psycopg2 directly — so anything else fails at
    startup with ModuleNotFoundError rather than at first query. Rewriting the
    scheme here keeps the app independent of how the variable happens to be
    written in each environment.
    """
    if not url:
        return url
    for prefix in ('postgresql+psycopg://', 'postgres://', 'postgresql://'):
        if url.startswith(prefix):
            return 'postgresql+psycopg2://' + url[len(prefix):]
    return url


def create_app():
    # Load environment variables
    load_dotenv()

    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

    # On Render every deploy gets its own static URL prefix (/static/v/<commit>/),
    # so browsers can keep JS, CSS and fonts until the next deploy instead of
    # asking again on every page load. ES module imports are relative, so the
    # modules imported by app.js inherit the prefix. Locally there is no
    # prefix and files revalidate, so edits show up on reload.
    static_version = (os.getenv('RENDER_GIT_COMMIT') or '')[:12]
    static_url_path = f'/static/v/{static_version}' if static_version else '/static'
    app = Flask(__name__, template_folder='templates', static_folder='static',
                static_url_path=static_url_path)
    if static_version:
        # Paths hardcoded in JS (e.g. /static/data/...) keep working unversioned
        app.add_url_rule('/static/<path:filename>', endpoint='static_unversioned',
                         view_func=app.send_static_file)
    
    # No CORS: the pages and the API share one origin, so browsers block every
    # other site from reading the API.

    # Configure app
    app.config['MAX_CONTENT_LENGTH'] = 1 * 1024 * 1024
    app.config['SESSION_PERMANENT'] = True
    # "Keep me signed in" lasts this long; other sessions end after 30 idle minutes
    # (functions.is_signed_in). File sessions are lost on each deploy either way.
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
    app.config["SESSION_TYPE"] = "filesystem"
    app.config['SESSION_FILE_DIR'] = os.path.join(app.root_path, '../flask_session')

    # Security settings from environment variables
    secret_key = os.getenv('SECRET_KEY')
    if not secret_key:
        raise RuntimeError("SECRET_KEY environment variable must be set")
    app.config['SECRET_KEY'] = secret_key
    app.config['USERNAME'] = os.getenv('USERNAME')
    app.config['PASSWORD'] = os.getenv('PASSWORD')
    app.config['TIMEZONE'] = pytz.timezone('Etc/GMT-3')

    # Dashboard authentication — no fallback; app must not start with missing credentials
    dashboard_username = os.getenv('DASHBOARD_USERNAME')
    dashboard_password = os.getenv('DASHBOARD_PASSWORD')
    if not dashboard_username or not dashboard_password:
        raise RuntimeError("DASHBOARD_USERNAME and DASHBOARD_PASSWORD environment variables must be set")
    app.config['DASHBOARD_USERNAME'] = dashboard_username
    app.config['DASHBOARD_PASSWORD'] = dashboard_password

    # Cookie security — Secure flag requires HTTPS; disable locally (Render sets RENDER env var)
    app.config['SESSION_COOKIE_SECURE'] = bool(os.getenv('RENDER'))
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Strict'

    # API endpoints
    app.config['BASEURL_1'] = 'https://seffaflik.epias.com.tr/electricity-service/'
    app.config['ORGANIZATION_LIST'] = 'v1/generation/data/organization-list'
    app.config['UEVCB_ENDPOINT'] = 'v1/generation/data/uevcb-list'
    app.config['DPP_ENDPOINT'] = 'v1/generation/data/dpp'
    app.config['DPP_FIRST_VERSION_ENDPOINT'] = 'v1/generation/data/dpp-first-version'
    app.config['POWERPLANT_ENDPOINT'] = 'v1/generation/data/powerplant-list'
    app.config['REALTIME_ENDPOINT'] = 'v1/generation/data/realtime-generation'
    app.config['AIC_ENDPOINT'] = 'v1/generation/data/aic'

    # Set up full URLs directly
    app.config['ORGANIZATION_LIST_URL'] = app.config['BASEURL_1'] + app.config['ORGANIZATION_LIST']
    app.config['UEVCB_URL'] = app.config['BASEURL_1'] + app.config['UEVCB_ENDPOINT']
    app.config['DPP_URL'] = app.config['BASEURL_1'] + app.config['DPP_ENDPOINT']
    app.config['DPP_FIRST_VERSION_URL'] = app.config['BASEURL_1'] + app.config['DPP_FIRST_VERSION_ENDPOINT']
    app.config['POWERPLANT_URL'] = app.config['BASEURL_1'] + app.config['POWERPLANT_ENDPOINT']
    app.config['REALTIME_URL'] = app.config['BASEURL_1'] + app.config['REALTIME_ENDPOINT']
    app.config['AIC_URL'] = app.config['BASEURL_1'] + app.config['AIC_ENDPOINT']

    # Configure database
    if os.getenv('USE_LOCAL_DB', 'false').lower() == 'true':
        _db_url = os.getenv('LOCAL_DATABASE_URL')
    else:
        _db_url = os.getenv('PRODUCTION_DATABASE_URL')
    app.config['SQLALCHEMY_DATABASE_URI'] = _normalise_db_url(_db_url)
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        'pool_pre_ping': True,
        'pool_recycle': 1800,
        'connect_args': {'connect_timeout': 10},
    }
    
    # Initialize database
    init_db(app)

    # Setup session
    Session(app)

    # Warn at startup for optional services whose absence causes silent failures later
    _optional_vars = {
        'SUPABASE_USER':      'Supabase analytics routes will return errors',
        'SUPABASE_PASSWORD':  'Supabase analytics routes will return errors',
        'XTRADERS_USERNAME':  'Meteologica solar data routes will return errors',
        'XTRADERS_PASSWORD':  'Meteologica solar data routes will return errors',
        'MODAL_CHRONOS_URL':  'Forecasting endpoint will raise on first call',
        'SENDER_EMAIL':       'Automated email reports will not send',
        'SENDER_PASSWORD':    'Automated email reports will not send',
        'RECIPIENT_EMAILS':   'Automated email reports will not send',
    }
    for _var, _consequence in _optional_vars.items():
        if not os.getenv(_var):
            app.logger.warning(f"Missing env var {_var!r}: {_consequence}")

    @app.after_request
    def cache_static_files(response):
        """Cache headers for static files.

        Versioned paths never change content, so browsers keep them for a year.
        The reference data under /static/data/ (tr-provinces.geojson is 242 KB)
        is long-cached at its unversioned path too, since it changes only when
        regenerated. Everything else keeps Flask's revalidating default.
        """
        if response.status_code != 200:
            return response
        if static_version and request.path.startswith(static_url_path + '/'):
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        elif request.path.startswith('/static/data/'):
            response.headers['Cache-Control'] = 'public, max-age=86400'
        return response

    @app.after_request
    def set_security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        response.headers['Permissions-Policy'] = 'geolocation=(), camera=(), microphone=()'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' "
                "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com "
                "https://code.jquery.com https://cdn.plot.ly https://cdn.sheetjs.com; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
            "font-src 'self' https://cdnjs.cloudflare.com; "
            # blob: lets Plotly's "Download plot as png" render the chart through an <img>
            "img-src 'self' data: blob:; "
            "connect-src 'self' https://cdn.jsdelivr.net; "
            "frame-src 'self'; "
            "frame-ancestors 'self';"
        )
        return response

    from .nav import nav_groups

    @app.context_processor
    def inject_nav():
        return {'nav_groups': nav_groups()}

    for code in (400, 404, 405, 500):
        app.register_error_handler(
            code, lambda e, code=code: (render_template(f'errors/error_{code}.html'), code))

    from .routes import register_blueprints
    register_blueprints(app)

    # Start background scheduler.
    # Dev (flask run with reloader): only start in the reloader child, not the parent watcher.
    # Production (gunicorn N workers): use a file lock so only the first worker starts it;
    # the others skip silently. The lock is held for the process lifetime so if that worker
    # dies and restarts, it re-acquires and starts again.
    # DISABLE_SCHEDULER=1 is for local runs: without it, a local server sends the daily
    # email and runs the sync jobs against whichever database .env points at.
    _should_start = (not app.debug) or (os.environ.get('WERKZEUG_RUN_MAIN') == 'true')
    if os.getenv('DISABLE_SCHEDULER', '').lower() in ('1', 'true', 'yes'):
        app.logger.info("DISABLE_SCHEDULER is set — scheduler not started")
        _should_start = False
    if _should_start:
        import fcntl as _fcntl
        _lock_path = os.path.join(app.root_path, '..', '.scheduler.lock')
        try:
            _lock_fd = open(_lock_path, 'w')
            _fcntl.flock(_lock_fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            app._scheduler_lock_fd = _lock_fd  # keep fd open so the lock persists
            from .tasks.scheduler import init_scheduler
            init_scheduler(app)
        except (IOError, OSError):
            app.logger.info("Scheduler already running in another worker — skipping start")

    return app
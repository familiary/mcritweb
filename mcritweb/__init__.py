import datetime
import json
import mimetypes
import os
import secrets
from urllib.parse import urlsplit

from flask import Flask, g, redirect, render_template, request, send_from_directory, url_for

#: Ceiling on TRUSTED_PROXY_COUNT. A CDN in front of a load balancer in front of NGINX
#: is three hops; nothing real is anywhere near this. The point is that a fat-fingered
#: count is refused loudly instead of installed: ProxyFix accepts x_for=1000000000
#: happily and then never matches a header, so every request falls back to the proxy's
#: address - the whole-instance login lockout this setting exists to prevent, restored
#: with nothing in the log to point at it.
MAX_TRUSTED_PROXY_COUNT = 16

#: What a page may load and send, scripts apart. Everything MCRITweb serves comes from its
#: own origin - no CDN, font service or analytics - so an injection that gets past
#: autoescaping finds nowhere else to fetch from, post a form to or send data to, no plugin
#: to load and no <base> to re-point every relative link with. img-src takes data: for
#: Bootstrap's SVG icons and Dropzone's file previews, and blob:, which can only name what
#: a script on the page made itself. The links to FKIE and Malpedia are navigations, which
#: none of this governs.
RESOURCE_POLICY = "; ".join([
    "frame-ancestors 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "connect-src 'self'",
    "font-src 'self'",
    "img-src 'self' data: blob:",
    "worker-src 'self'",
    "media-src 'none'",
    "manifest-src 'self'",
])

#: Which scripts a page runs: only a script element carrying the response's nonce, which
#: every template writes on its own and which injected markup cannot know, and whatever
#: such a script adds to the page itself ('strict-dynamic'): the CFG viewer's libraries
#: and its worker, Dropzone fetched on the first drag. 'self' would be ignored next to
#: 'strict-dynamic', so a <script src> under static/ needs the nonce like an inline one.
#: The onclick= and other handler attributes still run, until they are listeners, but
#: an injected <script> does not.
SCRIPT_POLICY = "script-src 'nonce-{nonce}' 'strict-dynamic' 'report-sample'; script-src-attr 'unsafe-inline'"

#: Browser features no page of MCRITweb uses, refused to every page and to anything a page
#: embeds, so that script injected into one cannot ask the user for them either. The
#: clipboard, which the copy buttons write to, is not among them.
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"


def _trusted_proxy_count(configured, logger):
    """Validate TRUSTED_PROXY_COUNT, or 0 - trust nothing - if it is not a hop count.

    Every rejection is a fall back to 0 and a warning, because the alternative is to
    guess: the value decides whose address the /login throttle meters, and a wrong guess
    is either a whole-instance lockout or a throttle an attacker can key themselves.

    `int()` alone is not this check. It accepts a bool - and `TRUSTED_PROXY_COUNT = True`
    is the plausible typo, an operator answering "yes, I am behind a proxy" without
    saying how many - landing on `1`, the blind one-hop default this setting exists to
    avoid. It also truncates a float, turning 1.9 into a confident 1. A string of digits
    is the one lenient case, because environment-driven config arrives as text and "2" is
    not ambiguous about anything.
    """
    if isinstance(configured, bool):
        value = None
    elif isinstance(configured, int):
        value = configured
    elif isinstance(configured, str):
        try:
            value = int(configured.strip())
        except ValueError:
            value = None
    else:
        value = None
    if value is None or not 0 <= value <= MAX_TRUSTED_PROXY_COUNT:
        logger.warning(
            "TRUSTED_PROXY_COUNT=%r is not a proxy hop count between 0 and %d; "
            "trusting no proxy, so request addresses will be the proxy's",
            configured, MAX_TRUSTED_PROXY_COUNT)
        return 0
    return value


#: What RESULT_CACHE_MAX_BYTES and RESULT_CACHE_MAX_FILES fall back to when the
#: configured value is not a bound.
RESULT_CACHE_DEFAULTS = {'RESULT_CACHE_MAX_BYTES': 1024 * 2**20, 'RESULT_CACHE_MAX_FILES': 1000}


def _result_cache_bound(name, configured, logger):
    """Validate one result cache bound: a non-negative int, a string of digits, or None.

    The bound is compared on every cache write, so a value that is not a number would
    fail there instead - after the report is written, turning every first view of a
    result into a 500 and leaving the cache untrimmed. Anything else is refused with a
    warning and the default is used, the same leniency and the same refusals as
    _trusted_proxy_count: a bool is not a size, and a float is not a count.
    """
    if configured is None:
        return None
    if isinstance(configured, bool):
        value = None
    elif isinstance(configured, int):
        value = configured
    elif isinstance(configured, str):
        try:
            value = int(configured.strip())
        except ValueError:
            value = None
    else:
        value = None
    if value is None or value < 0:
        logger.warning(
            "%s=%r is not a non-negative whole number or None; using the default of %d",
            name, configured, RESULT_CACHE_DEFAULTS[name])
        return RESULT_CACHE_DEFAULTS[name]
    return value


#: Where a browser sends CSP violation reports, named by the `report-to csp` directive and the
#: Reporting-Endpoints header. A template that forgets its nonce= shows up there instead of
#: failing silently in the field.
REPORT_POLICY = "report-to csp"

#: Largest report body taken, and how many distinct reports are remembered to log each once.
CSP_REPORT_MAX_BYTES = 16 * 1024
CSP_REPORT_SEEN_MAX = 1024

#: Request headers the Fetch Metadata check reads; responses vary on them.
FETCH_METADATA_HEADERS = "Sec-Fetch-Site, Sec-Fetch-Mode, Sec-Fetch-Dest"


def _report_url(value):
    """A URL from a report without query string or fragment, bounded in length: what a page
    was showing may have carried job ids or search terms."""
    if not isinstance(value, str):
        return ""
    try:
        parts = urlsplit(value)
    except ValueError:
        return ""
    return (parts._replace(query="", fragment="").geturl() if parts.scheme else value.split("?")[0])[:200]


def _csp_violations(payload):
    """The violation bodies of a Reporting API list (application/reports+json) or of one
    legacy application/csp-report document, normalised to one dict each."""
    if isinstance(payload, dict) and isinstance(payload.get("csp-report"), dict):
        legacy = payload["csp-report"]
        yield {
            "documentURL": legacy.get("document-uri"),
            "blockedURL": legacy.get("blocked-uri"),
            "effectiveDirective": legacy.get("effective-directive") or legacy.get("violated-directive"),
            "sample": legacy.get("script-sample"),
        }
        return
    for report in payload if isinstance(payload, list) else []:
        if isinstance(report, dict) and report.get("type") == "csp-violation" and isinstance(report.get("body"), dict):
            yield report["body"]


def create_app(test_config=None, instance_path=None):
    # NOTE: these are imported here rather than at module scope on purpose. Importing any
    # mcritweb submodule executes this file first, so module-level blueprint imports would
    # drag the entire application stack (mcrit, smda, numpy, PIL, networkx) into every
    # import - including a test that only wants a pure-python helper. See issue #88.
    from flask_dropzone import Dropzone

    from . import backend_errors, compression, db, manual
    from .csrf import CsrfProtect
    from .jobnames import folded_sample_ids, job_method_name, job_task, unique_blocks_samples
    from .search_highlighting import get_highlight_terms, split_search_matches
    from .secret_key import INSECURE_DEFAULT, load_or_create_secret_key
    from .theme import theme_context
    from .views import administration, analyze, api, authentication, data, explore
    from .views.client import get_client, get_family_entries, get_sample_entries, remember_samples
    from .views.matching_statistics import matching_statistics
    from .views.params import get_minhash_matching_label
    from .views.search import search_page
    from .views.utility import (
        describable_jobs,
        ensure_local_data_paths,
        forget_server_probe,
        get_mcritweb_version,
        job_is_describable,
    )

    # Flask sends a file with the type mimetypes guesses from /etc/mime.types, falling
    # back on Python's own table. Images without that file, such as python:3.12-slim,
    # have only the table, which knows no WOFF2 at all and WebP only from Python 3.13 on,
    # so the help page's WebP screenshot and the icon fonts went out as
    # application/octet-stream, and under nosniff the browser refuses those.
    mimetypes.add_type("image/webp", ".webp")
    mimetypes.add_type("font/woff2", ".woff2")

    # create and configure the app
    # instance_path is overridable so tests get their own cache/temp/uploads tree
    # instead of writing into the deployment's instance folder
    app = Flask(__name__, instance_relative_config=True, instance_path=instance_path)
    app.config.from_mapping(
        SECRET_KEY=INSECURE_DEFAULT,
        DATABASE=os.path.join(app.instance_path, 'mcritweb.sqlite'),
        # the session cookie is not needed by any script we ship, and a cross-site
        # navigation has no business carrying it. Defence in depth behind the CSRF
        # token, not a replacement for it - "Lax" still permits top-level GET.
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_HTTPONLY=True,
        # the session cookie is the entire proof of identity, and the reference
        # deployment (docker-mcrit) terminates TLS in NGINX in front of the app, so it
        # should never travel in the clear. Not while debugging, though: `flask_env.sh`
        # sets FLASK_DEBUG=1 for a local run over plain HTTP, where a secure-only cookie
        # is never sent back and login fails with nothing to point at. Set it explicitly
        # in instance/config.py to override either way.
        SESSION_COOKIE_SECURE=not app.debug,
        # named once the config has loaded, from what the cookie can carry - see below
        SESSION_COOKIE_NAME=None,
        # Werkzeug rejects a larger body with 413 before buffering it. This is a ceiling
        # on absurdity rather than a tuned limit: it applies to every route uniformly,
        # and /data/import takes whole-corpus exports, so it has to clear those. The
        # per-role cap below is the fine-grained control.
        MAX_CONTENT_LENGTH=1024 * 2**20,
        # Per-role ceiling on a query upload, in bytes. A role absent from the mapping is
        # uncapped beyond MAX_CONTENT_LENGTH. Issue #19: this was hardcoded at 1 MiB for
        # visitors, which is the right default but the wrong place for it.
        QUERY_UPLOAD_LIMITS={'visitor': 1 * 2**20},
        # Whether the API still accepts the pre-1.5.0 (32-character) API tokens. Issue
        # #250 retired them deliberately rather than leaving them valid forever: flip
        # this to False in instance/config.py to answer them with a 403 that says why.
        # The default stays True for one release so operators can warn their users
        # first - the settings page and the admin users page now point those out.
        ACCEPT_LEGACY_APITOKENS=True,
        # Bytes of a control flow graph that /explore/findLoops/ reads to look for loops.
        # A larger body is answered unread, without loops, and the graph is drawn without
        # them. A real 8000-block graph, the most loop analysis takes, is a few MB.
        FIND_LOOPS_MAX_BYTES=32 * 2**20,
        # Seconds to reuse the backend reachability answer for. `mcrit_server_required`
        # is on 36 routes and probed on every request to each of them, so a page load
        # could pay for several round-trips to say the same thing (issue #89). Short
        # enough that a backend going down is noticed almost at once; 0 disables the
        # cache and probes every time, which is what versions before this one did.
        MCRIT_SERVER_PROBE_TTL=5,
        # Bounds on instance/cache/results/, enforced whenever a report is added to it by
        # evicting the oldest reports first. An evicted report is simply fetched from the
        # backend again the next time it is viewed. The byte bound is the disk budget; the
        # file bound caps how many reports the directory holds whatever their size.
        # None lifts either bound. Issue #202.
        **RESULT_CACHE_DEFAULTS,
        # How many reverse proxies sit in front of this app, all of which append to
        # X-Forwarded-For. 0 means "served directly": nothing about the request is
        # taken from a header. See the block below create_app's config load.
        TRUSTED_PROXY_COUNT=0,
        # (connect, read) seconds every MCRIT client call may take. requests waits forever
        # by default, so a backend that is down or hung held a gunicorn thread for good:
        # under the gthread worker docker-mcrit runs, gunicorn's -t does not reclaim it.
        # 280 s stays under the 300 s docker-mcrit's NGINX waits, so a slow backend ends in
        # MCRITweb's own error page rather than a 504 from the proxy. None waits forever.
        # Honoured by mcrit releases whose McritClient has a `timeout`; older ones ignore it.
        MCRIT_CLIENT_TIMEOUT=(10, 280),
        # The Strict-Transport-Security header, which tells a browser that reached
        # MCRITweb over HTTPS to use nothing else for it from then on; None sends none. It
        # goes only on a request that came over HTTPS - through a proxy that terminates
        # TLS, that takes TRUSTED_PROXY_COUNT. The default leaves out `preload`. A browser
        # acts on the first such header of a response only, which is this one, so behind a
        # reverse proxy that sends HSTS itself (docker-mcrit's NGINX does, with `preload`)
        # set this to None, so the header is sent once.
        STRICT_TRANSPORT_SECURITY='max-age=31536000; includeSubDomains',
    )

    if test_config is None:
        # load the instance config, if it exists, when not testing
        app.config.from_pyfile('config.py', silent=True)

    else:
        # load the test config if passed in
        app.config.from_mapping(test_config)

    # checked here rather than on use, where a value that is not a number would fail
    # every cache write - see _result_cache_bound
    for name in RESULT_CACHE_DEFAULTS:
        app.config[name] = _result_cache_bound(name, app.config.get(name), app.logger)

    # Behind a reverse proxy - and the recommended deployment, docker-mcrit, terminates
    # TLS in NGINX in front of this app - the only peer the WSGI server ever sees is the
    # proxy, so `request.remote_addr` is the proxy's address on every request. Anything
    # keyed on it then meters the whole internet into one bucket: the /login throttle
    # (#101) would refuse *everybody* for the length of its window after ten failures
    # from anyone, and would meter nothing per attacker, which is the protection it
    # exists to provide. ProxyFix rewrites REMOTE_ADDR from X-Forwarded-For.
    #
    # The count is the operator's to give, and the default is 0 - trust nothing.
    # X-Forwarded-For is client-supplied until a proxy we trust has appended to it, so
    # trusting it uninvited is how a working throttle becomes a no-op: an attacker sends
    # a fresh value per request and every request is a new bucket, or picks a victim's
    # address and spends their budget for them. A directly served instance must not be
    # made worse by this setting existing.
    #
    # N counts hops from the RIGHT: ProxyFix takes the Nth value from the end of the
    # header, which is the only part of it a trusted proxy wrote (NGINX's
    # `proxy_add_x_forwarded_for` appends), and ignores whatever the client put to its
    # left. Both ways of getting N wrong are documented in the README: too low meters a
    # proxy again, too high hands the key to the client.
    #
    # A value that is not a hop count falls back to 0 rather than to ProxyFix's own
    # default, which trusts one hop: a typo in instance/config.py must fail closed.
    trusted_proxy_count = _trusted_proxy_count(
        app.config.get('TRUSTED_PROXY_COUNT', 0), app.logger)
    app.config['TRUSTED_PROXY_COUNT'] = trusted_proxy_count
    if trusted_proxy_count:
        from werkzeug.middleware.proxy_fix import ProxyFix
        # ProxyFix defaults x_for and x_proto to 1, so every count is passed explicitly.
        #
        # x_proto is 1 at every hop count, and that is not an oversight. The two headers
        # are written differently: a proxy *appends* to X-Forwarded-For
        # (`$proxy_add_x_forwarded_for`), so its depth grows with the chain, but it
        # *replaces* X-Forwarded-Proto (`$scheme`), so the header carries exactly one
        # value - the innermost trusted proxy's - however many proxies there are.
        # Asking for the Nth value of a one-value header gets None, and ProxyFix then
        # leaves the scheme alone: at TRUSTED_PROXY_COUNT = 2 behind TLS every
        # `url_for(..., _external=True)` would silently come out http://, including the
        # registration link admin_server.html hands the admin to send to people.
        #
        # -Host, -Port and -Prefix change what the app believes its own address is,
        # which nothing here needs and which a proxy that does not set them would leave
        # forgeable, so they stay off.
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=trusted_proxy_count,
            x_proto=1,
            x_host=0,
            x_port=0,
            x_prefix=0,
        )

    # To enable profiling, put "PROFILER=True" in your config.py (stored in instance folder)
    profiling = False
    try:
        profiling = app.config.get("PROFILER")
    except KeyError:
        pass

    if app.debug and profiling:
        from werkzeug.middleware.profiler import ProfilerMiddleware
        app.config["PROFILE"] = True
        profile_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "instance", "profiler")
        os.makedirs(profile_dir, exist_ok=True)
        app.wsgi_app = ProfilerMiddleware(
            app.wsgi_app,
            restrictions=[30],
            profile_dir=profile_dir,
            filename_format="{method}-{path}-{time:.0f}-{elapsed:.0f}ms.prof",
        )

    # ensure the instance and cache folders exists
    ensure_local_data_paths(app)

    # the reachability cache is a module global, so it outlives an application object.
    # A new app has no prior knowledge of the backend, and saying so here is also what
    # keeps one test's cached answer from leaking into the next. See issue #89.
    forget_server_probe()

    # after the config has loaded, so an explicit key in instance/config.py wins
    if app.config['SECRET_KEY'] == INSECURE_DEFAULT:
        app.config['SECRET_KEY'] = load_or_create_secret_key(app.instance_path)

    # The session cookie is __Host-session where it can be, which a browser takes only from
    # this host, over HTTPS, for the whole site. Under a plain name, a sibling subdomain -
    # or anyone in the middle of a plain-HTTP request to this host before the user signs
    # in - can set a session cookie of their own, validly signed for their own account,
    # that the browser then sends in place of ours, or one that logs the user out. The
    # prefix demands Secure, Path=/ and no Domain, so a cookie without all three - plain
    # HTTP with SESSION_COOKIE_SECURE = False, shared across subdomains, under a path -
    # keeps "session", as does a name set in instance/config.py.
    if app.config['SESSION_COOKIE_NAME'] is None:
        cookie_path = app.config['SESSION_COOKIE_PATH'] or app.config['APPLICATION_ROOT']
        host_only = app.config['SESSION_COOKIE_SECURE'] and not app.config['SESSION_COOKIE_DOMAIN'] and cookie_path == '/'
        app.config['SESSION_COOKIE_NAME'] = '__Host-session' if host_only else 'session'

    csrf = CsrfProtect(app)
    # authenticates by `apitoken` header, never by the session cookie, so a
    # cross-site request has nothing to ride on. See mcritweb/csrf.py.
    csrf.exempt(api.bp)
    # a token looked for in the form would have the whole upload parsed before
    # analyze.query could refuse one over the caller's cap. See mcritweb/csrf.py.
    csrf.header_only(analyze.query)

    @app.before_request
    def fetch_metadata():
        # runs before the user is loaded (authentication's hook is registered after this one):
        # a request another site made to us is refused before it can ride on the session.
        # Headers a browser always sends; one that is missing is a client that is not a
        # browser (the /api consumers, curl) or an old one, and those pass.
        site = request.headers.get("Sec-Fetch-Site")
        if site in (None, "same-origin", "none"):
            return None
        # browsers report with their own metadata; /api is token-authenticated, never by cookie
        if request.endpoint == "csp_report" or request.blueprint == "api":
            return None
        if (request.method in ("GET", "HEAD") and request.headers.get("Sec-Fetch-Mode") == "navigate"
                and request.headers.get("Sec-Fetch-Dest") not in ("object", "embed")):
            return None
        return "Cross-site requests are not accepted.", 403

    @app.after_request
    def vary_on_fetch_metadata(response):
        # appended: a Vary a view set (Cookie, Accept-Encoding) must survive
        response.vary.update(h.strip() for h in FETCH_METADATA_HEADERS.split(","))
        return response

    seen_reports = set()

    @app.post("/csp-report")
    def csp_report():
        # no login and no database: a browser sends this while a page is already broken, and
        # the body is the page's to write, so it is capped, trimmed and logged once
        length = request.content_length
        if length is not None and length > CSP_REPORT_MAX_BYTES:
            return "", 413
        body = request.stream.read(CSP_REPORT_MAX_BYTES + 1)
        if len(body) > CSP_REPORT_MAX_BYTES:
            return "", 413
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            # not JSON, or nested deeper than the parser recurses: either way not a report
            return "", 204
        for violation in _csp_violations(payload):
            document = _report_url(violation.get("documentURL"))
            blocked = _report_url(violation.get("blockedURL"))
            directive = str(violation.get("effectiveDirective") or "")[:50]
            key = (directive, blocked, urlsplit(document).path)
            if key in seen_reports:
                continue
            if len(seen_reports) >= CSP_REPORT_SEEN_MAX:
                seen_reports.clear()
            seen_reports.add(key)
            sample = violation.get("sample")
            app.logger.warning(
                "CSP violation: %s blocked %r on %r (sample: %r)",
                directive, blocked, document, sample[:80] if isinstance(sample, str) else "")
        return "", 204

    csrf.exempt(csp_report)

    db.init_app(app)
    db.migrate(app)
    app.register_blueprint(explore.bp)
    app.register_blueprint(analyze.bp)
    app.register_blueprint(authentication.bp)
    app.register_blueprint(administration.bp)
    app.register_blueprint(data.bp)
    app.register_blueprint(api.bp)
    # a failed backend call answers with a page saying so, not a stack trace (#43)
    backend_errors.register(app)
    app.config['MCRITWEB_VERSION'] = get_mcritweb_version()
    # gzip the text responses for deployments without a compressing proxy (issue #63)
    compression.register(app)
    app.config['DROPZONE_DEFAULT_MESSAGE'] = "Drop file or click here to import"
    app.config['DROPZONE_ALLOWED_FILE_CUSTOM'] = True
    app.config['DROPZONE_ALLOWED_FILE_TYPE'] = ""
    # sends the token as an X-CSRF-Token header on every upload; it reads the token
    # through app.extensions["csrf"], which CsrfProtect registered above
    app.config['DROPZONE_ENABLE_CSRF'] = True
    Dropzone(app)

    @app.after_request
    def no_content_sniffing(response):
        # nothing we serve relies on the browser guessing a type; without this a
        # response with a wrong or missing Content-Type can still be read as HTML
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    @app.template_global()
    def csp_nonce():
        # drawn for each response, never reused: a nonce one page showed would let markup
        # injected into the next run as if it were ours. See SCRIPT_POLICY
        if "csp_nonce" not in g:
            g.csp_nonce = secrets.token_urlsafe(16)
        return g.csp_nonce

    @app.after_request
    def no_framing_by_other_sites(response):
        # a page of ours inside another site's frame can be dressed up to make a logged-in
        # user click something they cannot see. SameSite=Lax already keeps the session
        # cookie out of a cross-site frame in current browsers; these say it outright, the
        # CSP for browsers that read it and X-Frame-Options for those that do not. The CSP
        # carries SCRIPT_POLICY and the rest of RESOURCE_POLICY with it
        response.headers.setdefault(
            "Content-Security-Policy", SCRIPT_POLICY.format(nonce=csp_nonce()) + "; " + RESOURCE_POLICY + "; " + REPORT_POLICY)
        response.headers.setdefault("Reporting-Endpoints", f'csp="{url_for("csp_report")}"')
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        return response

    @app.after_request
    def no_embedding_by_other_sites(response):
        # nothing of ours is meant to be loaded by another site's page: an image, script or
        # fetch from elsewhere gets no readable response
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        return response

    @app.after_request
    def no_referrer_to_other_sites(response):
        # our URLs carry job ids, sample hashes and search terms. Current browsers send
        # another site only our origin by default, but that still names an instance that
        # may be internal, and an older browser sends the whole URL. Requests within
        # MCRITweb keep their Referer
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.after_request
    def no_features_nothing_uses(response):
        response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        return response

    @app.after_request
    def https_stays_https(response):
        # both only over HTTPS: a browser ignores HSTS on a plain-HTTP response, and
        # Chromium logs an error for COOP on every plain-HTTP page off the loopback
        # address, which a deployment served that way would otherwise carry on all of them
        if request.is_secure:
            # a site that opens MCRITweb gets no handle on its window to navigate it or
            # count its frames with; a window MCRITweb opens keeps its own
            response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
            if app.config['STRICT_TRANSPORT_SECURITY']:
                response.headers.setdefault("Strict-Transport-Security", app.config['STRICT_TRANSPORT_SECURITY'])
        return response

    @app.template_filter('silent')
    def silent(input):
        return ""

    @app.template_filter('capitalize_all')
    def capitalize_all(input):
        return " ".join(map(str.capitalize, input.split(" ")))

    @app.template_filter('getattr')
    def _getattr(obj, attr, default):
        return getattr(obj, attr, default)

    @app.template_filter('job_name')
    def job_name(method):
        return job_method_name(method)

    @app.template_filter('job_task')
    def job_task_filter(job):
        return job_task(job)

    # the jobs list and the result page name a unique blocks job's samples the way its
    # Task row does (issue #300)
    app.add_template_filter(unique_blocks_samples, 'unique_blocks_samples')
    # and the ids that line folds, which the Task row lists under it
    app.add_template_filter(folded_sample_ids, 'folded_sample_ids')

    @app.template_filter('date')
    def date(input):
        if isinstance(input, datetime.datetime):
            return input.strftime("%Y-%m-%d")
        elif isinstance(input, str):
            return input[:10]
        # a sample submitted without a timestamp has none, which would print as "None"
        return ""

    @app.template_filter('time')
    def time(input):
        return input[11:19]

    @app.template_filter('date_time')
    def date_time(input):
        return input[:10] + ' ' + input[11:19]
    

    # the colour theme (#70): load_logged_in_user resolves it onto g.theme, and every
    # template - base.html above all - renders it from these. A page rendered before that
    # hook ran, or without a request, has nobody signed in, and gets what a signed-out page gets.
    @app.context_processor
    def colour_theme():
        return theme_context(getattr(g, "theme", db.NEW_THEME))

    @app.template_global()
    def join_hint_strings(list_of_strings):
        return "\n".join(sorted(list_of_strings))

    # marking the search term in the rows it matched (issue #45). Both hand out plain
    # strings and never markup - the <mark> element is written by the mark() macro in
    # templates/table/links.html, so autoescaping still covers the term and the name
    # it was found in. See mcritweb/search_highlighting.py.
    app.add_template_filter(get_highlight_terms, 'search_terms')
    app.add_template_global(split_search_matches, 'split_search_matches')

    # the backend's match_aggregation describes the whole job and is never revised by
    # filtering, so a result page narrowed to one family or sample has to recompute it
    # over the matches it is showing - see the module docstring and issue #38
    app.add_template_global(matching_statistics, "matching_statistics")

    # Nothing job_row prints about a job is stored: parameters, arguments, sample_ids,
    # family_id, sample_id, sha256 and the rest are all rebuilt from the payload on
    # access and raise for one it cannot be rebuilt from. The macro has to ask before
    # it tries, because a template has no try/except: without this, one bad job takes
    # down whichever listing shows it rather than just its own row.
    app.add_template_global(job_is_describable)

    # a global rather than a template variable: the job table macro is reached from a
    # dozen templates, all of which would otherwise have to pass this through
    @app.template_global()
    def minhash_matching_label(job_info):
        return get_minhash_matching_label(job_info)

    # the user manual. Public, and deliberately not under /admin: it was the only
    # route in that blueprint without an admin gate, which made the prefix a lie.
    # Rendered from docs/manual/README.md, which is the only copy - see issue #91.
    @app.route('/help')
    def help():
        return render_template('help.html', manual=manual.render(url_for('help_image', filename='')))

    # the manual's screenshots stay next to the markdown so its relative links work
    # for readers on GitHub, which is that copy's whole purpose
    @app.route('/help/images/<path:filename>')
    def help_image(filename):
        return send_from_directory(manual.IMAGE_DIRECTORY, filename)

    @app.route('/', methods=('GET', 'POST'))
    def index():
        if g.first_user:
            return redirect(url_for("authentication.register"))
        if request.method == 'POST':
            return redirect(url_for("explore.search", query=request.form["Search"]))
        elif g.user is None or g.user.role == 'pending':
            # index.html shows these callers nothing, so querying the backend for
            # them only spends its time. A role decorator cannot do this job: index
            # is also the first-user entry point and has to reach the redirect above.
            return render_template("index.html", samples={}, families={}, latest_samples=[], jobs=[])
        else:
            client = get_client()
            jobs = client.getQueueData(0, 5, method="getMatchesForSample", state="finished", ascending=False)
            latest_samples = []
            # already the bounded way to ask: one query, sorted by the sample_id index and
            # cut at five. Asked before the job rows are filled, since a sample that was
            # just submitted is often the one that was just matched.
            sample_results = search_page(client, "samples", "", is_ascending=False, cursor=None, sort_by="sample_id", limit=5)
            if sample_results:
                latest_samples = sample_results.entries
            remember_samples(latest_samples)
            # One job among the five newest finished matches that cannot supply these
            # took the index down for every logged-in user - this is the page they all
            # land on. The row macro still lists it; only the lookups skip it (#115).
            described_jobs = describable_jobs(jobs or [])
            samples_by_id = get_sample_entries(sample_id for job in described_jobs for sample_id in job.sample_ids or [])
            families_by_id = get_family_entries(job.family_id for job in described_jobs if job.family_id is not None)
            return render_template("index.html", samples=samples_by_id, families=families_by_id, latest_samples=latest_samples, jobs=jobs)

    return app
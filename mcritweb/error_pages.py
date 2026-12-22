"""The 403 and 404 pages, on the site's own layout instead of Werkzeug's bare ones.

Nothing here asks the backend, so both render while it is down.
"""

from flask import g, render_template, request
from werkzeug.exceptions import HTTPException


def register(app):
    # registered for HTTPException, not for 403 and 404: Flask asks every handler of a
    # status code before any handler of a class, so app handlers for the codes would take
    # them away from the JSON handler of the /api blueprint
    @app.errorhandler(HTTPException)
    def error_page(error):
        is_api = request.path == '/api' or request.path.startswith('/api/')
        if is_api or error.code not in (403, 404):
            return error
        return render_template('error_page.html', code=error.code, required_role=g.get('required_role')), error.code

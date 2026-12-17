from flask import Blueprint
from flask import current_app as app
from flask import render_template as rt
from flask import send_from_directory
from werkzeug import Response

from shhh.constants import (DEFAULT_EXPIRATION_TIME_VALUE,
                            DEFAULT_READ_TRIES_VALUE,
                            READ_TRIES_VALUES,
                            EXPIRATION_TIME_VALUES)

web = Blueprint("web", __name__, url_prefix="/")


@web.get("/")
def create() -> str:
    return rt("create.html",
              secret_max_length=app.config["SHHH_SECRET_MAX_LENGTH"],
              expiration_time_values=EXPIRATION_TIME_VALUES,
              default_expiration_time_value=DEFAULT_EXPIRATION_TIME_VALUE,
              read_tries_values=READ_TRIES_VALUES,
              default_read_tries_value=DEFAULT_READ_TRIES_VALUE)


@web.get("/secret")
def created() -> str:
    return rt("created.html")


@web.get("/secret/<external_id>")
def read(external_id: str) -> str:
    return rt("read.html", external_id=external_id)


@web.get("/robots.txt")
def robots_dot_txt() -> Response:
    if app.static_folder is None:
        return Response("Not found", status=404)
    return send_from_directory(app.static_folder, "robots.txt")

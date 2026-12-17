from __future__ import annotations

import gzip
import logging
import secrets
from http import HTTPStatus
from io import BytesIO
from typing import TYPE_CHECKING

from flask import Flask, Response, render_template as rt, g, request
from flask_alembic import Alembic
from flask_assets import Bundle
from werkzeug.middleware.proxy_fix import ProxyFix

from shhh import __version__, config
from shhh.adapters import orm
from shhh.api.api import api
from shhh.constants import EnvConfig
from shhh.extensions import assets, db, scheduler
from shhh.scheduler import tasks
from shhh.web import web

if TYPE_CHECKING:
    from flask_apscheduler import APScheduler
    from flask_assets import Environment
    from werkzeug.exceptions import NotFound, InternalServerError


def create_app(env: EnvConfig) -> Flask:
    """Application factory."""
    logging.basicConfig(
        level=logging.INFO,
        format=("[%(asctime)s] [sev %(levelno)s] [%(levelname)s] "
                "[%(name)s]> %(message)s"),
        datefmt="%a, %d %b %Y %H:%M:%S",
    )
    app = Flask(__name__)
    config_obj = _get_config(env)
    app.config.from_object(config_obj)
    _apply_proxy_fix(app)
    _check_host_config(app, env)
    _register_extensions(app)

    with app.app_context():
        _register_blueprints(app)
        orm.start_mappers()

        scheduler._scheduler.start()
        _add_scheduler_jobs(scheduler)

        assets.manifest = False
        assets.cache = False
        _compile_static_assets(assets)

    app.context_processor(_inject_global_vars)
    _register_before_request_handlers(app)
    _register_after_request_handlers(app)
    _register_error_handlers(app)
    return app


def _get_config(env: EnvConfig) -> type[config.DefaultConfig]:
    if env not in set(EnvConfig):
        raise RuntimeError(f"{env=} specified in FLASK_ENV is not supported")

    configurations = {
        EnvConfig.TESTING: config.TestConfig,
        EnvConfig.DEV_LOCAL: config.DevelopmentConfig,
        EnvConfig.DEV_DOCKER: config.DevelopmentConfig,
        EnvConfig.HEROKU: config.HerokuConfig,
        EnvConfig.PRODUCTION: config.ProductionConfig,
    }
    return configurations[env]


def _apply_proxy_fix(app: Flask) -> None:
    if trusted_proxies := app.config["SHHH_TRUSTED_PROXIES"]:
        app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
            app.wsgi_app,
            x_for=trusted_proxies,
            x_proto=trusted_proxies)


def _check_host_config(app: Flask, env: EnvConfig) -> None:
    production = env in (EnvConfig.PRODUCTION, EnvConfig.HEROKU)
    if production and not app.config["SHHH_HOST"]:
        app.logger.warning(
            "SHHH_HOST is not set, secret links will use the host and "
            "scheme of each request")


def _register_before_request_handlers(app: Flask) -> None:
    app.before_request(_make_csp_nonce)


def _register_after_request_handlers(app: Flask) -> None:
    app.after_request(_optimize_response)
    app.after_request(_add_security_headers)
    app.after_request(_disable_caching)


def _register_error_handlers(app: Flask) -> None:
    app.register_error_handler(HTTPStatus.NOT_FOUND, _not_found_error)
    app.register_error_handler(HTTPStatus.INTERNAL_SERVER_ERROR,
                               _internal_server_error)


def _register_blueprints(app: Flask) -> None:
    app.register_blueprint(api)
    app.register_blueprint(web)


def _register_extensions(app: Flask) -> None:
    alembic = Alembic(metadatas={"default": orm.metadata})
    alembic.init_app(app)
    assets.init_app(app)
    db.init_app(app)
    scheduler.init_app(app)


def _add_scheduler_jobs(scheduler: APScheduler) -> None:
    scheduler.add_job(id="delete_expired_records",
                      func=tasks.delete_expired_records,
                      trigger="interval",
                      seconds=60)


def _compile_static_assets(app_assets: Environment) -> None:
    assets_to_compile = (("js", ("create", "created", "read")),
                         (("css", ("styles", ))))
    for k, v in assets_to_compile:
        for file in v:
            bundle = Bundle(f"src/{k}/{file}.{k}",
                            filters=f"{k}min",
                            output=f"dist/{k}/{file}.min.{k}")
            app_assets.register(file, bundle)
            bundle.build()


def _inject_global_vars() -> dict[str, str]:
    return {"version": __version__}


def _not_found_error(error: NotFound) -> tuple[str, HTTPStatus]:
    return rt("error.html", error=error), HTTPStatus.NOT_FOUND


def _internal_server_error(
        error: InternalServerError) -> tuple[str, HTTPStatus]:
    return rt("error.html", error=error), HTTPStatus.INTERNAL_SERVER_ERROR


def _make_csp_nonce() -> None:
    g.csp_nonce = secrets.token_urlsafe(16)


def _optimize_response(response: Response) -> Response:
    """Use gzip compression on responses, for clients accepting it."""
    # do not gzip below 500 bytes, on JSON content, or on partial, empty or
    # already encoded responses
    if (response.status_code != HTTPStatus.OK
            or response.content_length is None or response.content_length < 500
            or response.mimetype == "application/json"
            or "Content-Encoding" in response.headers):
        return response

    response.vary.add("Accept-Encoding")
    if not request.accept_encodings.quality("gzip"):
        return response

    response.direct_passthrough = False

    gzip_buffer = BytesIO()
    gzip_file = gzip.GzipFile(mode="wb", compresslevel=6, fileobj=gzip_buffer)
    gzip_file.write(response.get_data())
    gzip_file.close()

    response.set_data(gzip_buffer.getvalue())
    response.headers.remove("Content-Length")
    response.headers.add("Content-Encoding", "gzip")
    return response


def _disable_caching(response: Response) -> Response:
    """Keep secrets and their links out of browser and proxy caches."""
    if request.endpoint != "static":
        response.headers.set("Cache-Control", "no-store")
    return response


def _add_security_headers(response: Response) -> Response:
    nonce = g.get("csp_nonce", "")
    response.headers.set("X-Frame-Options", "DENY")
    response.headers.set("X-Content-Type-Options", "nosniff")
    if request.is_secure:
        response.headers.set("Strict-Transport-Security",
                             "max-age=63072000; includeSubDomains")
    # the read page URL holds the secret id, never send it to other sites
    response.headers.set("Referrer-Policy", "no-referrer")
    response.headers.set("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.set(
        "Permissions-Policy",
        "accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
        "magnetometer=(), microphone=(), payment=(), usb=()")
    response.headers.set(
        "Content-Security-Policy",
        "default-src 'self'; "
        "img-src 'self' data: blob:; "
        "object-src 'none'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        f"script-src-elem 'self' 'nonce-{nonce}'; "
        f"style-src 'self' 'nonce-{nonce}'; "
        f"style-src-elem 'self' 'nonce-{nonce}'; "
        "connect-src 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'")
    return response

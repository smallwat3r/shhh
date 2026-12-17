import gzip
from http import HTTPStatus
from unittest.mock import PropertyMock, patch

import pytest
from flask import Flask, url_for

from shhh.constants import EnvConfig
from shhh.entrypoint import _apply_proxy_fix, _check_host_config


def test_create_route(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(url_for("web.create"))
    assert response.status_code == HTTPStatus.OK


def test_robots_dot_txt_route(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(url_for("web.robots_dot_txt"))
        response.close()  # avoid unclosed file warning
    assert response.status_code == HTTPStatus.OK


def test_robots_dot_txt_no_static_folder(app):
    with app.test_request_context(), app.test_client() as test_client:
        with patch.object(Flask,
                          "static_folder",
                          new_callable=PropertyMock,
                          return_value=None):
            response = test_client.get(url_for("web.robots_dot_txt"))
    assert response.status_code == HTTPStatus.NOT_FOUND


def test_read_route(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(
            url_for("web.read", external_id="fK6YTEVO2bvOln7pHOFi"))
    assert response.status_code == HTTPStatus.OK


def _text(response):
    data = response.get_data()
    if response.headers.get("Content-Encoding") == "gzip":
        data = gzip.decompress(data)
    return data.decode()


def test_created_route(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(url_for("web.created"))
    assert response.status_code == HTTPStatus.OK


def test_created_route_ignores_query_string(app):
    # the page must not display a link or date given in its URL
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(
            url_for("web.created",
                    link="https://evil.example/secret/z6HNg2dCcvvaOXli1z3x",
                    expires_on="forged date"))
    assert response.status_code == HTTPStatus.OK
    assert "evil.example" not in _text(response)
    assert "forged date" not in _text(response)


def test_route_not_found(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get("/notfound")
    assert response.status_code == HTTPStatus.NOT_FOUND


def test_hsts_header_on_secure_request(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(url_for("web.create"),
                                   base_url="https://localhost")
    assert response.status_code == HTTPStatus.OK
    assert response.headers.get("Strict-Transport-Security") == \
        "max-age=63072000; includeSubDomains"


def test_responses_are_not_cached(app):
    with app.test_request_context(), app.test_client() as test_client:
        for url in (url_for("web.create"),
                    url_for("web.read", external_id="fK6YTEVO2bvOln7pHOFi"),
                    url_for("api.secret",
                            external_id="fK6YTEVO2bvOln7pHOFi",
                            passphrase="Hello123")):
            response = test_client.get(url)
            assert response.headers.get("Cache-Control") == "no-store"


def test_static_files_can_be_cached(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(url_for("static", filename="robots.txt"))
        response.close()  # avoid unclosed file warning
    assert response.status_code == HTTPStatus.OK
    assert response.headers.get("Cache-Control") != "no-store"


@pytest.fixture
def behind_proxy(app, monkeypatch):
    """Serve the app behind one trusted proxy, without SHHH_HOST."""
    monkeypatch.setitem(app.config, "SHHH_TRUSTED_PROXIES", 1)
    monkeypatch.setitem(app.config, "SHHH_HOST", None)
    monkeypatch.setattr(app, "wsgi_app", app.wsgi_app)
    _apply_proxy_fix(app)


def _create_secret(app, headers):
    with app.test_request_context(), app.test_client() as test_client:
        return test_client.post(url_for("api.secret"),
                                json={
                                    "secret": "message",
                                    "passphrase": "Hello123"
                                },
                                headers=headers)


def test_https_detected_behind_trusted_proxy(app, behind_proxy):
    response = _create_secret(app, {"X-Forwarded-Proto": "https"})
    assert response.status_code == HTTPStatus.CREATED
    assert response.get_json()["response"]["link"].startswith("https://")
    assert "Strict-Transport-Security" in response.headers


def test_forwarded_headers_ignored_by_default(app, monkeypatch):
    monkeypatch.setitem(app.config, "SHHH_HOST", None)
    response = _create_secret(app, {"X-Forwarded-Proto": "https"})
    assert response.status_code == HTTPStatus.CREATED
    assert response.get_json()["response"]["link"].startswith("http://")
    assert "Strict-Transport-Security" not in response.headers


def test_untrusted_host_rejected(app, monkeypatch):
    monkeypatch.setitem(app.config, "TRUSTED_HOSTS", ["shhh.example.com"])
    with app.test_client() as test_client:
        trusted = test_client.get("/", base_url="https://shhh.example.com")
        untrusted = test_client.get("/", base_url="https://evil.example")
    assert trusted.status_code == HTTPStatus.OK
    assert untrusted.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.parametrize("env, host, warned",
                         ((EnvConfig.PRODUCTION, None, True),
                          (EnvConfig.HEROKU, None, True),
                          (EnvConfig.PRODUCTION, "https://shhh.test", False),
                          (EnvConfig.DEV_DOCKER, None, False)))
def test_warn_when_shhh_host_unset_in_production(app,
                                                 monkeypatch,
                                                 caplog,
                                                 env,
                                                 host,
                                                 warned):
    monkeypatch.setitem(app.config, "SHHH_HOST", host)
    _check_host_config(app, env)
    assert ("SHHH_HOST is not set" in caplog.text) is warned


def test_security_headers(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(url_for("web.create"))
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
    csp = [
        directive.strip()
        for directive in response.headers["Content-Security-Policy"].split(";")
    ]
    for directive in ("default-src 'self'",
                      "object-src 'none'",
                      "form-action 'self'",
                      "frame-ancestors 'none'",
                      "base-uri 'self'"):
        assert directive in csp


def test_gzip_only_when_accepted(app):
    with app.test_request_context(), app.test_client() as test_client:
        plain = test_client.get(url_for("web.create"))
        gzipped = test_client.get(url_for("web.create"),
                                  headers={"Accept-Encoding": "gzip"})
        refused = test_client.get(url_for("web.create"),
                                  headers={"Accept-Encoding": "gzip;q=0"})
    assert "Content-Encoding" not in plain.headers
    assert "Content-Encoding" not in refused.headers
    assert gzipped.headers["Content-Encoding"] == "gzip"
    assert gzip.decompress(gzipped.get_data()).startswith(b"<!DOCTYPE html>")
    for response in (plain, gzipped, refused):
        assert "Accept-Encoding" in response.vary


def test_gzip_skips_partial_content(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(url_for("static",
                                           filename="src/js/read.js"),
                                   headers={
                                       "Accept-Encoding": "gzip",
                                       "Range": "bytes=0-999"
                                   })
        response.close()  # avoid unclosed file warning
    assert response.status_code == HTTPStatus.PARTIAL_CONTENT
    assert "Content-Encoding" not in response.headers

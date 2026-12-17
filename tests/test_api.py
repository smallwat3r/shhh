import json
from base64 import urlsafe_b64decode
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from flask import url_for
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from shhh.api.handlers import ReadHandler
from shhh.constants import Message, Status
from shhh.domain import model
from shhh.extensions import db


@pytest.fixture
def post_payload() -> dict[str, str]:
    return {"secret": "message", "passphrase": "Hello123", "expire": "3d"}


@pytest.fixture
def secret(post_payload) -> model.Secret:
    secret = model.Secret.encrypt(message=post_payload["secret"],
                                  passphrase=post_payload["passphrase"],
                                  expire_code=post_payload["expire"])
    db.session.add(secret)
    db.session.commit()
    return secret


def test_api_post_create_secret(app, post_payload):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"), json=post_payload)
    data = response.get_json()
    assert response.status_code == HTTPStatus.CREATED

    # ensure all the keys are present in the response
    for field in ("status", "details", "external_id", "link", "expires_on"):
        assert field in data["response"].keys()

    # test status is correct
    assert data["response"]["status"] == Status.CREATED

    # test expiry date is correct
    assert data["response"]["expires_on"].split(" at ")[0] == (
        datetime.now() + timedelta(days=3)).strftime("%B %d, %Y")

    # test the generated link uses the custom SHHH_HOST variable
    hostname = urlparse(data["response"]["link"]).netloc
    assert hostname == "test.test"

    # test the record is persisted
    external_id = data["response"]["external_id"]
    record = db.session.query(model.Secret).filter(
        model.Secret.has_external_id(external_id)).one_or_none()
    assert record is not None


def test_api_post_wrong_expire_value(app, post_payload):
    post_payload["expire"] = "12m"
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"), json=post_payload)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    data = response.get_json()
    assert data["response"]["status"] == Status.ERROR
    assert data["response"]["details"] == ("Must be one of: 10m, 30m, 1h, "
                                           "3h, 6h, 1d, 2d, 3d, 5d, 7d.")


@pytest.mark.parametrize("field", ("passphrase", "secret"))
def test_api_post_missing_required_field(app, post_payload, field):
    post_payload.pop(field)
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"), json=post_payload)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    data = response.get_json()
    assert data["response"]["status"] == Status.ERROR
    assert data["response"]["details"] == "Missing data for required field."


@pytest.mark.parametrize("payload", ([], ["secret"], "secret", 1, None))
def test_api_post_payload_not_an_object(app, payload):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"),
                                    data=json.dumps(payload),
                                    content_type="application/json")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.get_json()["response"]["status"] == Status.ERROR


@pytest.mark.parametrize("passphrase",
                         ("hello", "Hello", "Helloooo", "h3lloooo"))
def test_api_post_weak_passphrase(app, post_payload, passphrase):
    post_payload["passphrase"] = passphrase
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"), json=post_payload)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    data = response.get_json()
    assert data["response"]["status"] == Status.ERROR
    assert data["response"]["details"] == (
        "Sorry, your passphrase is too weak. It needs minimum 8 "
        "characters, with 1 number and 1 uppercase.")


def test_api_post_secret_too_long(app, post_payload):
    post_payload["secret"] = "MoreThan20Characters!"
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"), json=post_payload)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    data = response.get_json()
    assert data["response"]["status"] == Status.ERROR
    assert data["response"]["details"] == ("The secret should not exceed "
                                           "20 characters.")


def test_api_post_body_too_large(app, post_payload):
    post_payload["secret"] = "x" * app.config["MAX_CONTENT_LENGTH"]
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"), json=post_payload)
    assert response.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE


def test_api_post_longest_secret_fits_body_limit(app,
                                                 monkeypatch,
                                                 post_payload):
    # the body size limit derives from the default secret max length
    monkeypatch.setitem(app.config, "SHHH_SECRET_MAX_LENGTH", 250)
    post_payload["secret"] = "\U0001F600" * 250  # escaped as 12 bytes each
    body = json.dumps(post_payload, ensure_ascii=True)
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.secret"),
                                    data=body,
                                    content_type="application/json")
    assert response.status_code == HTTPStatus.CREATED


@pytest.fixture(params=("POST", "GET"))
def read(request, app):
    """Read a secret through the API, with the current POST endpoint and the
    deprecated GET one."""

    def read_secret(external_id, passphrase):
        with app.test_request_context(), app.test_client() as test_client:
            if request.param == "GET":
                return test_client.get(
                    url_for("api.secret",
                            external_id=external_id,
                            passphrase=passphrase))
            return test_client.post(url_for("api.read"),
                                    json={
                                        "external_id": external_id,
                                        "passphrase": passphrase
                                    })

    return read_secret


def test_api_read_wrong_passphrase(read, secret):
    response = read(secret.external_id, "wrong!")
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    data = response.get_json()

    db.session.refresh(secret)

    assert data["response"]["status"] == Status.INVALID
    assert data["response"]["msg"] == Message.INVALID.format(
        remaining=secret.tries)


def test_api_read_exceeded_tries(read, secret):
    # set only one try to remain on secret
    secret.tries = 1
    db.session.commit()

    external_id = secret.external_id

    response = read(external_id, "wrong!")
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    data = response.get_json()
    assert data["response"]["status"] == Status.INVALID
    assert data["response"]["msg"] == Message.EXCEEDED

    secret = db.session.query(model.Secret).filter(
        model.Secret.has_external_id(external_id)).one_or_none()

    # the secret should have been deleted
    assert secret is None


def test_api_message_expired(read):
    response = read("123456", "Hello123")
    assert response.status_code == HTTPStatus.NOT_FOUND
    data = response.get_json()
    assert data["response"]["status"] == Status.EXPIRED
    assert data["response"]["msg"] == Message.NOT_FOUND


def test_api_read_secret(read, secret, post_payload):
    external_id = secret.external_id
    response = read(external_id, post_payload["passphrase"])
    assert response.status_code == HTTPStatus.OK
    data = response.get_json()
    assert data["response"]["status"] == Status.SUCCESS
    assert data["response"]["msg"] == post_payload["secret"]

    secret = db.session.query(model.Secret).filter(
        model.Secret.has_external_id(external_id)).one_or_none()

    # the secret should have been deleted
    assert secret is None


@pytest.mark.parametrize("field", ("external_id", "passphrase"))
def test_api_read_missing_required_field(app, field):
    payload = {"external_id": "123456", "passphrase": "Hello123"}
    payload.pop(field)
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(url_for("api.read"), json=payload)
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    data = response.get_json()
    assert data["response"]["status"] == Status.ERROR
    assert data["response"]["details"] == "Missing data for required field."


def test_api_read_ignores_form_data(app, secret, post_payload):
    # a cross-site form can't send JSON, it must not be able to read secrets
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.post(
            url_for("api.read"),
            data={
                "external_id": secret.external_id,
                "passphrase": post_payload["passphrase"]
            })
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


@pytest.mark.parametrize("external_id",
                         ("", "a" * 21, "abc$", "abc\n", "../secret"))
def test_api_read_invalid_external_id(read, external_id):
    response = read(external_id, "Hello123")
    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    data = response.get_json()
    assert data["response"]["status"] == Status.ERROR
    assert data["response"]["details"] == "Invalid secret id."


def _run_after(app, monkeypatch, owner, name, *calls):
    """Run calls right after owner.name returns or raises, each with its own
    database session, as concurrent requests would."""
    method, pending = getattr(owner, name), list(calls)

    def interleaved(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        finally:
            while pending:
                call = pending.pop(0)
                with app.app_context():
                    call()

    monkeypatch.setattr(owner, name, interleaved)


def test_api_concurrent_wrong_passphrases_use_all_tries(
        app, read, secret, monkeypatch):
    secret.tries = 3
    db.session.commit()
    external_id = secret.external_id

    def guess():
        read(external_id, "Wrong123")

    _run_after(app, monkeypatch, model.Secret, "decrypt", guess, guess)
    guess()

    # three attempts were made, the secret should have been deleted
    assert db.session.query(model.Secret).filter(
        model.Secret.has_external_id(external_id)).one_or_none() is None


def test_api_concurrent_reads_reveal_secret_once(app,
                                                 read,
                                                 secret,
                                                 post_payload,
                                                 monkeypatch):
    external_id, passphrase = secret.external_id, post_payload["passphrase"]
    responses = []

    def read_secret():
        responses.append(read(external_id, passphrase))

    _run_after(app, monkeypatch, model.Secret, "decrypt", read_secret)
    read_secret()

    assert sorted(r.status_code
                  for r in responses) == [HTTPStatus.OK, HTTPStatus.NOT_FOUND]


def test_api_read_secret_deleted_after_attempt_used(app,
                                                    read,
                                                    secret,
                                                    post_payload,
                                                    monkeypatch):
    external_id, passphrase = secret.external_id, post_payload["passphrase"]
    responses = []

    def read_secret():
        responses.append(read(external_id, passphrase))

    # another request reads the secret between this one using its attempt
    # and loading the secret
    _run_after(app, monkeypatch, ReadHandler, "_use_attempt", read_secret)
    read_secret()

    assert [r.status_code
            for r in responses] == [HTTPStatus.OK, HTTPStatus.NOT_FOUND]


def test_api_read_expired_secret(read, secret, post_payload):
    # the secret expired, but the scheduler has not deleted it yet
    secret.date_expires = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.session.commit()

    response = read(secret.external_id, post_payload["passphrase"])
    assert response.status_code == HTTPStatus.NOT_FOUND
    data = response.get_json()
    assert data["response"]["status"] == Status.EXPIRED
    assert data["response"]["msg"] == Message.NOT_FOUND


def test_api_post_database_error_triggers_rollback(app, post_payload):
    with app.test_request_context(), app.test_client() as test_client:
        side_effect = Exception("DB error")
        with patch.object(db.session, "commit", side_effect=side_effect):
            with patch.object(db.session, "rollback") as mock_rollback:
                response = test_client.post(url_for("api.secret"),
                                            json=post_payload)

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    data = response.get_json()
    assert data["response"]["status"] == Status.ERROR
    assert data["response"]["details"] == Message.UNEXPECTED
    mock_rollback.assert_called_once()


def test_secret_encrypt_invalid_expire_code():
    with pytest.raises(RuntimeError, match="Could not set expiry date"):
        model.Secret.encrypt(message="test",
                             passphrase="Hello123",
                             expire_code="1x")


def test_secret_encrypt_uses_kdf_iterations():
    secret = model.Secret.encrypt(message="test",
                                  passphrase="Hello123",
                                  expire_code="1d")
    iterations = urlsafe_b64decode(secret.encrypted_text)[16:20]
    assert int.from_bytes(iterations, "big") == model.KDF_ITERATIONS


def test_secret_decrypt_with_previous_iterations():
    # secrets created before the iterations were raised must stay readable
    secret = model.Secret.encrypt(message="test",
                                  passphrase="Hello123",
                                  expire_code="1d",
                                  iterations=100_000)
    assert secret.decrypt("Hello123") == "test"


def test_secret_repr_hides_external_id():
    secret = model.Secret.encrypt(message="test",
                                  passphrase="Hello123",
                                  expire_code="1d",
                                  iterations=1)
    assert secret.external_id not in repr(secret)
    assert secret.fingerprint in repr(secret)


def test_database_errors_hide_parameters():
    with pytest.raises(OperationalError) as exc_info:
        db.session.execute(text("SELECT * FROM missing WHERE x = :value"),
                           {"value": "s3cr3t"})
    assert "s3cr3t" not in str(exc_info.value)

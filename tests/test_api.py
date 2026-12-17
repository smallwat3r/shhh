from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from flask import url_for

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


def test_api_get_wrong_passphrase(app, secret):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(
            url_for("api.secret",
                    external_id=secret.external_id,
                    passphrase="wrong!"))
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    data = response.get_json()

    db.session.refresh(secret)

    assert data["response"]["status"] == Status.INVALID
    assert data["response"]["msg"] == Message.INVALID.format(
        remaining=secret.tries)


def test_api_get_exceeded_tries(app, secret):
    # set only one try to remain on secret
    secret.tries = 1
    db.session.commit()

    external_id = secret.external_id

    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(
            url_for("api.secret",
                    external_id=secret.external_id,
                    passphrase="wrong!"))
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    data = response.get_json()
    assert data["response"]["status"] == Status.INVALID
    assert data["response"]["msg"] == Message.EXCEEDED

    secret = db.session.query(model.Secret).filter(
        model.Secret.has_external_id(external_id)).one_or_none()

    # the secret should have been deleted
    assert secret is None


def test_api_message_expired(app):
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(
            url_for("api.secret", external_id="123456", passphrase="Hello123"))
    assert response.status_code == HTTPStatus.NOT_FOUND
    data = response.get_json()
    assert data["response"]["status"] == Status.EXPIRED
    assert data["response"]["msg"] == Message.NOT_FOUND


def test_api_read_secret(app, secret, post_payload):
    external_id = secret.external_id
    with app.test_request_context(), app.test_client() as test_client:
        response = test_client.get(
            url_for("api.secret",
                    external_id=external_id,
                    passphrase=post_payload["passphrase"]))
    assert response.status_code == HTTPStatus.OK
    data = response.get_json()
    assert data["response"]["status"] == Status.SUCCESS
    assert data["response"]["msg"] == post_payload["secret"]

    secret = db.session.query(model.Secret).filter(
        model.Secret.has_external_id(external_id)).one_or_none()

    # the secret should have been deleted
    assert secret is None


def _read(app, external_id, passphrase):
    with app.test_request_context(), app.test_client() as test_client:
        return test_client.get(
            url_for("api.secret",
                    external_id=external_id,
                    passphrase=passphrase))


def _run_during_decrypt(app, monkeypatch, *calls):
    """Run calls while a request is checking its passphrase, each with its
    own database session, as concurrent requests would."""
    decrypt, pending = model.Secret.decrypt, list(calls)

    def interleaved_decrypt(secret, passphrase):
        while pending:
            call = pending.pop(0)
            with app.app_context():
                call()
        return decrypt(secret, passphrase)

    monkeypatch.setattr(model.Secret, "decrypt", interleaved_decrypt)


def test_api_concurrent_wrong_passphrases_use_all_tries(
        app, secret, monkeypatch):
    secret.tries = 3
    db.session.commit()
    external_id = secret.external_id

    def guess():
        _read(app, external_id, "Wrong123")

    _run_during_decrypt(app, monkeypatch, guess, guess)
    _read(app, external_id, "Wrong123")

    # three attempts were made, the secret should have been deleted
    assert db.session.query(model.Secret).filter(
        model.Secret.has_external_id(external_id)).one_or_none() is None


def test_api_concurrent_reads_reveal_secret_once(app,
                                                 secret,
                                                 post_payload,
                                                 monkeypatch):
    external_id, passphrase = secret.external_id, post_payload["passphrase"]
    responses = []

    def read():
        responses.append(_read(app, external_id, passphrase))

    _run_during_decrypt(app, monkeypatch, read)
    read()

    assert sorted(r.status_code
                  for r in responses) == [HTTPStatus.OK, HTTPStatus.NOT_FOUND]


def test_api_read_expired_secret(app, secret, post_payload):
    # the secret expired, but the scheduler has not deleted it yet
    secret.date_expires = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.session.commit()

    response = _read(app, secret.external_id, post_payload["passphrase"])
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

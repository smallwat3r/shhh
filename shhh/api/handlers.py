from __future__ import annotations

from abc import ABC, abstractmethod
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast

from cryptography.fernet import InvalidToken
from flask import current_app as app, make_response
from sqlalchemy import delete, update

from shhh.api.schemas import ErrorResponse, ReadResponse, WriteResponse
from shhh.constants import ClientType, Message, Status
from shhh.domain import model
from shhh.extensions import db
from shhh.liveness import db_liveness_ping

if TYPE_CHECKING:
    from flask import Response
    from marshmallow import ValidationError
    from sqlalchemy import Executable
    from sqlalchemy.engine import CursorResult

    from shhh.api.schemas import CallableResponse


class Handler(ABC):

    @abstractmethod
    def handle(self) -> tuple[CallableResponse, HTTPStatus]:
        pass  # pragma: no cover

    def make_response(self) -> Response:
        response, code = self.handle()
        return make_response(response(), code)


class ReadHandler(Handler):

    def __init__(self, external_id: str, passphrase: str) -> None:
        self.external_id = external_id
        self.passphrase = passphrase

    @db_liveness_ping(ClientType.WEB)
    def handle(self) -> tuple[ReadResponse, HTTPStatus]:
        # The attempt is used up before the passphrase is checked, in one
        # atomic statement, so concurrent requests can't share an attempt.
        if not self._use_attempt():
            return self._not_found()

        secret = db.session.query(model.Secret).filter(
            model.Secret.has_external_id(self.external_id)).one_or_none()
        if secret is None:
            return self._not_found()
        secret_repr, remaining = str(secret), secret.tries

        try:
            message = secret.decrypt(self.passphrase)
        except InvalidToken:
            if remaining > 0:
                app.logger.info(
                    "%s wrong passphrase used. Number of tries remaining: %s",
                    secret_repr,
                    remaining)
                return (ReadResponse(
                    Status.INVALID,
                    Message.INVALID.value.format(remaining=remaining)),
                        HTTPStatus.UNAUTHORIZED)

            self._delete()
            app.logger.info("%s tries to open secret exceeded", secret_repr)
            return (ReadResponse(Status.INVALID, Message.EXCEEDED),
                    HTTPStatus.UNAUTHORIZED)

        # Only the request that deletes the secret may reveal it, so it can
        # never be read twice.
        if not self._delete():
            return self._not_found()
        app.logger.info("%s was decrypted and deleted", secret_repr)
        return ReadResponse(Status.SUCCESS, message), HTTPStatus.OK

    @staticmethod
    def _not_found() -> tuple[ReadResponse, HTTPStatus]:
        return (ReadResponse(Status.EXPIRED, Message.NOT_FOUND),
                HTTPStatus.NOT_FOUND)

    @staticmethod
    def _execute(statement: Executable) -> int:
        """Execute and commit a statement, return the number of rows hit."""
        result = cast("CursorResult[Any]", db.session.execute(statement))
        db.session.commit()
        return result.rowcount

    def _use_attempt(self) -> bool:
        statement = update(model.Secret).where(
            model.Secret.has_external_id(self.external_id),
            ~model.Secret.has_expired(),
            model.Secret.has_tries_left()).values(
                tries=model.Secret.tries_after_attempt())
        # The secret is loaded again after this, so skip evaluating the
        # criteria against the objects already in the session.
        return self._execute(
            statement.execution_options(synchronize_session=False)) > 0

    def _delete(self) -> bool:
        statement = delete(model.Secret).where(
            model.Secret.has_external_id(self.external_id))
        return self._execute(statement) > 0


class WriteHandler(Handler):

    def __init__(self, passphrase: str, secret: str, expire: str,
                 tries: int) -> None:
        self.passphrase = passphrase
        self.secret = secret
        self.expire = expire
        self.tries = tries

    @db_liveness_ping(ClientType.WEB)
    def handle(self) -> tuple[WriteResponse | ErrorResponse, HTTPStatus]:
        try:
            encrypted_secret = model.Secret.encrypt(message=self.secret,
                                                    passphrase=self.passphrase,
                                                    expire_code=self.expire,
                                                    tries=self.tries)
            db.session.add(encrypted_secret)
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            app.logger.exception("Failed to create secret: %s", exc)
            return (ErrorResponse(Message.UNEXPECTED),
                    HTTPStatus.INTERNAL_SERVER_ERROR)
        app.logger.info("%s created", str(encrypted_secret))
        return (WriteResponse(encrypted_secret.external_id,
                              encrypted_secret.expires_on_text),
                HTTPStatus.CREATED)


class ErrorHandler(Handler):

    def __init__(self, error_exc: ValidationError) -> None:
        self.error_exc = error_exc

    def handle(self) -> tuple[ErrorResponse, HTTPStatus]:
        messages = self.error_exc.normalized_messages()
        error = ""
        for source in ("json", "query"):
            for _, message in messages.get(source, {}).items():
                error += f"{message[0]} "
        return ErrorResponse(error.strip()), HTTPStatus.UNPROCESSABLE_ENTITY

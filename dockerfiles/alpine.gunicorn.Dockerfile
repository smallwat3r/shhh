# Dockerfile using Gunicorn, multi-stage build, and non-root user

# Stage 1: Builder
FROM python:3.12-alpine3.21@sha256:d4f9227f21409479c7fe92288f2e40b1a56ae591c8ad3b5446dfeaef90f67857 AS builder

RUN apk add --no-cache \
      gcc g++ musl-dev libffi-dev openssl-dev postgresql-dev \
      nodejs yarn

WORKDIR /opt/shhh

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt

COPY package.json yarn.lock ./
RUN mkdir -p /opt/shhh/shhh/static/vendor \
 && yarn install --frozen-lockfile --ignore-scripts \
      --modules-folder=/opt/shhh/shhh/static/vendor

# Stage 2: Runtime
FROM python:3.12-alpine3.21@sha256:d4f9227f21409479c7fe92288f2e40b1a56ae591c8ad3b5446dfeaef90f67857

RUN apk add --no-cache libpq

ENV TZ=UTC
WORKDIR /opt/shhh

ARG GROUP=app USER=shhh UID=1001 GID=1001
RUN addgroup --gid "$GID" "$GROUP" \
 && adduser --uid "$UID" --disabled-password --gecos "" --ingroup "$GROUP" "$USER"

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/shhh/shhh/static/vendor /opt/shhh/shhh/static/vendor

COPY wsgi.py .
COPY shhh ./shhh

# The code and dependencies stay owned by root, so the app user can't modify
# them. It can only write the static bundles Flask-Assets builds on startup,
# and the bytecode is compiled ahead as it can't write it either.
RUN python -m compileall -q /opt/shhh \
 && chown -R "$USER:$GROUP" /opt/shhh/shhh/static/dist

USER $USER
ENV PATH="/opt/venv/bin:${PATH}"

EXPOSE 8081

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget --quiet --tries=1 --spider http://127.0.0.1:8081/ || exit 1

CMD ["gunicorn", "-b", ":8081", "-w", "3", "wsgi:app", "--preload"]

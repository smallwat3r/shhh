# This Dockerfile starts the application using the basic Flask
# development server. It is intended for development use only,
# not for production.

FROM python:3.12-alpine3.21@sha256:d4f9227f21409479c7fe92288f2e40b1a56ae591c8ad3b5446dfeaef90f67857

RUN apk add --no-cache \
      gcc g++ musl-dev libffi-dev openssl-dev mariadb-dev \
      nodejs yarn

ENV TZ=UTC

WORKDIR /opt/shhh

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY requirements.txt requirements.mysql.txt ./
RUN pip install --no-cache-dir --require-hashes \
      -r requirements.txt -r requirements.mysql.txt

COPY wsgi.py .
COPY shhh ./shhh

COPY package.json yarn.lock ./
RUN mkdir -p /opt/shhh/shhh/static/vendor \
 && yarn install --frozen-lockfile --ignore-scripts \
      --modules-folder=/opt/shhh/shhh/static/vendor

EXPOSE 8081

RUN python -m flask --version
CMD ["python", "-m", "flask", "run", "--host=0.0.0.0", "--port", "8081", "--reload"]

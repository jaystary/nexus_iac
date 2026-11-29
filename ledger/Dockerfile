# The cost ledger's publisher (ledger/publish.py with dbt-athena and git), run by the host chart's CronJob kosten/kosten-publisher
# (docs/SPEC.md 6.12). Build context: ledger/. The base is the mirrored line of infra/spiegel/images.txt; the build and push
# are a hand step (tools/ausrollen/ausserhalb-iac.md), the digest goes into spec.kosten.abbild of the installation manifest.
ARG REGISTRY
# Upstream dbt-core 1.11.16 supports Python <=3.13 (not 3.15); kept on Python 3.13.18.
FROM ${REGISTRY}/spiegel/docker.io/library/python:3.13.18-alpine3.24@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e
COPY requirements.txt /opt/ledger/requirements.txt
# mmh3 4.1.0 (a dependency of dbt-athena) has no wheel for CPython 3.13 on musl, so pip builds it; the compiler goes again.
RUN apk add --no-cache git \
    && apk add --no-cache --virtual .bau build-base \
    && python3 -m venv /opt/ledger/venv \
    && /opt/ledger/venv/bin/python -m pip install --no-cache-dir --disable-pip-version-check --no-deps --require-hashes \
      -r /opt/ledger/requirements.txt \
    && apk del .bau \
    && /opt/ledger/venv/bin/python -I -c 'import boto3, dbt.adapters.athena'
COPY . /opt/ledger/ledger/
RUN /opt/ledger/venv/bin/python -I -m compileall -q /opt/ledger/ledger > /dev/null
WORKDIR /opt/ledger
USER 65532:65532
ENTRYPOINT ["/opt/ledger/venv/bin/python", "/opt/ledger/ledger/publish.py"]

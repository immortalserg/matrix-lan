# Build from runtime/build (the parent of this directory).
# Initial shared runtime; Alpine binaries and native WeChat require separate
# compatibility work before this image replaces the existing services.
FROM dock.mau.dev/mautrix/signal:latest@sha256:69f4efa37aaf20f1d4e2d579872b8c09496be3161e70c248193b11f93779157c AS signal
FROM dock.mau.dev/mautrix/whatsapp:v26.10 AS whatsapp
FROM dock.mau.dev/mautrix/telegram:v26.10 AS telegram
FROM dock.mau.dev/mautrix/meta:ig-v26.10 AS instagram
FROM dock.mau.dev/mautrix/twitter@sha256:0d9a50b02d9cef28b39ad9460846b42c20bf916c1d7c4b70840defc9d2746ac4 AS twitter
FROM dock.mau.dev/mautrix/linkedin@sha256:bfd2ddcd2572a092b3bb4a34b448da913392ff88d38284cba775b3325585a665 AS linkedin
FROM golang:1-alpine3.24 AS facebook
RUN apk add --no-cache git ca-certificates build-base olm-dev
WORKDIR /build
COPY facebook/source/ .
RUN go build -tags goolm -p 2 -o /mautrix-meta ./cmd/mautrix-meta
FROM golang:1.25-bookworm AS go-build
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev libsqlite3-dev libolm-dev ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /src/email
COPY email/source/ .
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build CGO_ENABLED=1 go build -trimpath -o /out/matrimail ./cmd/matrimail
WORKDIR /src/tiktok
COPY tiktok/source/ .
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build CGO_ENABLED=1 go build -trimpath -o /out/matrix-tiktok ./cmd/matrix-tiktok

FROM mcr.microsoft.com/playwright/python:v1.56.0-noble
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libolm3 libsqlite3-0 ca-certificates tzdata binutils && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir playwright==1.56.0 aiohttp==3.13.2 Pillow==11.3.0 psycopg2-binary==2.9.10 PyYAML==6.0.2
COPY --from=go-build /out/ /usr/local/bin/
# Keep Alpine executables with their original library trees. Do not overwrite
# Ubuntu system libraries; make-launchers.sh (below) generates a launcher for
# each of them that selects the matching musl loader.
COPY --from=signal / /opt/bridge-roots/signal/
COPY --from=whatsapp / /opt/bridge-roots/whatsapp/
COPY --from=telegram / /opt/bridge-roots/telegram/
COPY --from=instagram / /opt/bridge-roots/instagram/
COPY --from=twitter / /opt/bridge-roots/twitter/
COPY --from=linkedin / /opt/bridge-roots/linkedin/
COPY --from=facebook /mautrix-meta /opt/bridge-roots/instagram/usr/bin/mautrix-facebook
COPY bridges/make-launchers.sh /usr/local/sbin/make-launchers.sh
# Fails the build if a bridge executable, its loader or a shared library is missing.
RUN chmod 755 /usr/local/sbin/make-launchers.sh \
 && make-launchers.sh whatsapp /opt/bridge-roots/whatsapp usr/bin/mautrix-whatsapp \
 && make-launchers.sh telegram /opt/bridge-roots/telegram usr/bin/mautrix-telegram \
 && make-launchers.sh signal /opt/bridge-roots/signal usr/bin/mautrix-signal \
 && make-launchers.sh instagram /opt/bridge-roots/instagram usr/bin/mautrix-meta \
 && make-launchers.sh facebook /opt/bridge-roots/instagram usr/bin/mautrix-facebook \
 && make-launchers.sh twitter /opt/bridge-roots/twitter usr/bin/mautrix-twitter \
 && make-launchers.sh linkedin /opt/bridge-roots/linkedin usr/bin/mautrix-linkedin
COPY threads/*.py threads/*.js /opt/bridges/threads/
COPY social/*.py social/*.js /opt/bridges/social/
COPY shopping/*.py shopping/*.js /opt/bridges/shopping/
COPY imo/*.py imo/*.js /opt/bridges/imo/
COPY wechat/*.py /opt/bridges/wechat/
COPY bridges/manager.py bridges/storage.py bridges/sql_storage.py bridges/pg_schema.py /opt/bridges/
ENV PYTHONPATH=/opt/bridges
ENV PYTHONUNBUFFERED=1
WORKDIR /opt/bridges
RUN install -d -m 0700 -o 10001 -g 10001 /var/log/matrix-bridges
USER 10001:10001
ENTRYPOINT ["python", "/opt/bridges/manager.py"]

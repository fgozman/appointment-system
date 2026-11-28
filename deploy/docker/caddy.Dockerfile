# syntax=docker/dockerfile:1.7
# Staging edge (DEPLOYMENT.md 10): Caddy with the per-IP rate limit module, which stock Caddy
# lacks. Tag: appointments-caddy:<caddy version>-<git sha>.
#   docker build -f deploy/docker/caddy.Dockerfile --build-arg GIT_SHA=$(git rev-parse HEAD) .
ARG CADDY_BUILDER=caddy:2.11.9-builder-alpine@sha256:86e132d1d6db8850352b2dbc15f82a4cb25363ac305ee41e11405873e5931f37
ARG CADDY_IMAGE=caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
# github.com/mholt/caddy-ratelimit, pinned to a commit.
ARG RATELIMIT_VERSION=5625512f24f6f59d6f64fb3aafe5eecff0b286db
# Dependency floors for fixes not yet in a Caddy release (T-D-02, Trivy).
ARG XNET_VERSION=v0.62.0

FROM ${CADDY_BUILDER} AS build
ARG RATELIMIT_VERSION
ARG XNET_VERSION
RUN xcaddy build \
      --with github.com/mholt/caddy-ratelimit@${RATELIMIT_VERSION} \
      --replace golang.org/x/net=golang.org/x/net@${XNET_VERSION}

FROM ${CADDY_IMAGE}
ARG GIT_SHA=unknown
ARG SOURCE_REPOSITORY=https://github.com/example/appointment-system
LABEL org.opencontainers.image.title="appointments-caddy" \
      org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.revision="${GIT_SHA}"
COPY --from=build /usr/bin/caddy /usr/bin/caddy
COPY deploy/caddy/Caddyfile /etc/caddy/Caddyfile

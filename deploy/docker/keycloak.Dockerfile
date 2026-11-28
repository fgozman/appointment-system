# syntax=docker/dockerfile:1.7
# Keycloak image (DEPLOYMENT.md 5.2): build-time options baked in, started `--optimized`.
# Tag: appointments-keycloak:<keycloak version>-<git sha>. Build from the repository root:
#   docker build -f deploy/docker/keycloak.Dockerfile --build-arg GIT_SHA=$(git rev-parse HEAD) .
# Runtime options (hostname, proxy headers, database, cache stack jdbc-ping) come from the
# environment (DEPLOYMENT.md 6.2). Runs as Keycloak's non-root user (uid 1000).
ARG KEYCLOAK_IMAGE=quay.io/keycloak/keycloak:26.8.2@sha256:7e66a96e4739239070aeaf72e4c5decf0f7f682cfc725b9f7ea2b336eaba38b3

FROM ${KEYCLOAK_IMAGE} AS builder
ENV KC_DB=postgres \
    KC_HEALTH_ENABLED=true \
    KC_METRICS_ENABLED=true \
    KC_CACHE=ispn
RUN /opt/keycloak/bin/kc.sh build

FROM ${KEYCLOAK_IMAGE}
ARG GIT_SHA=unknown
ARG BUILD_DATE=unknown
ARG SOURCE_REPOSITORY=https://github.com/example/appointment-system
LABEL org.opencontainers.image.title="appointments-keycloak" \
      org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${BUILD_DATE}"
COPY --from=builder /opt/keycloak/ /opt/keycloak/
USER 1000
EXPOSE 8080 9000 7800 57800
ENTRYPOINT ["/opt/keycloak/bin/kc.sh", "start", "--optimized"]

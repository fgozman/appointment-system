# syntax=docker/dockerfile:1.7
# Daily logical backup job (DEPLOYMENT.md 14): pg_dump of `appointments` and `keycloak`,
# encrypted client-side by an rclone crypt remote to EU object storage, 14 days kept; writes
# backup_last_success_timestamp_seconds for node-exporter's textfile collector (13.1).
# Also runs the restore drill (T-D-10). Tag: appointments-backup:<git sha>.
ARG POSTGRES_IMAGE=postgres:16.10-alpine@sha256:029660641a0cfc575b14f336ba448fb8a75fd595d42e1fa316b9fb4378742297
ARG RCLONE_IMAGE=rclone/rclone:1.76.0@sha256:7cbeec24a44f206067597c0368be4de90ae19a64d5113c7d1938bd737a81e466

FROM ${RCLONE_IMAGE} AS rclone

FROM ${POSTGRES_IMAGE}
ARG GIT_SHA=unknown
ARG SOURCE_REPOSITORY=https://github.com/example/appointment-system
LABEL org.opencontainers.image.title="appointments-backup" \
      org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.revision="${GIT_SHA}"
COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
COPY deploy/backup/*.sh /usr/local/bin/
USER 70:70
ENTRYPOINT ["/usr/local/bin/backup.sh"]
CMD ["daily"]

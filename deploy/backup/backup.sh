#!/bin/sh
# Logical backups (DEPLOYMENT.md 14) in the appointments-backup image.
#
#   backup.sh daily            wait for BACKUP_AT (UTC, HH:MM) every day, then `once`
#   backup.sh once             dump every database of BACKUP_DATABASES now
#   backup.sh latest <db>      print the newest dump of <db> (restore drill, runbook R-04)
#   backup.sh fetch <db> <out> copy the newest dump of <db> to <out> (decrypted)
#   backup.sh health           container healthcheck (the daily loop is alive)
#
# Connection: libpq variables (PGHOST, PGPORT, PGUSER, PGPASSWORD, PGSSLMODE, PGSSLROOTCERT).
# Storage: the rclone remote `backup` (RCLONE_CONFIG_BACKUP_*), a crypt remote over EU object
# storage, so dumps are encrypted before they leave the host. Dumps stream straight from
# pg_dump to the remote (nothing on local disk); names: <prefix>/<db>/<db>-<UTC time>.dump.
# On success writes backup_last_success_timestamp_seconds{kind} for every kind in
# BACKUP_KINDS (logical; staging also base) into TEXTFILE_DIR for node-exporter. In
# production BASE_BACKUP_TIMESTAMP_CMD may print the epoch of the provider's latest base
# backup, recorded as kind="base". Never logs credentials.
set -eu
# shellcheck disable=SC3040  # busybox ash (the image's sh) supports pipefail
set -o pipefail

: "${BACKUP_DATABASES:=appointments keycloak}"
: "${BACKUP_PREFIX:=backups}"
: "${BACKUP_KINDS:=logical}"
: "${BACKUP_RETENTION_DAYS:=14}"
: "${BACKUP_AT:=02:30}"
: "${TEXTFILE_DIR:=/textfile}"
HEARTBEAT=/tmp/backup-heartbeat

log() { printf '{"level":"%s","logger":"backup","message":"%s"}\n' "$1" "$2"; }

dump_name() { printf '%s/%s/%s-%s.dump' "$BACKUP_PREFIX" "$1" "$1" "$(date -u +%Y%m%dT%H%M%SZ)"; }

latest() {
  rclone lsf --files-only "backup:$BACKUP_PREFIX/$1/" | grep -E "^$1-[0-9]{8}T[0-9]{6}Z\.dump$" |
    sort | tail -n 1 | sed "s|^|$BACKUP_PREFIX/$1/|"
}

write_metrics() {
  now=$(date -u +%s)
  tmp="$TEXTFILE_DIR/.backup.prom.$$"
  {
    echo "# HELP backup_last_success_timestamp_seconds Unix time of the last successful backup."
    echo "# TYPE backup_last_success_timestamp_seconds gauge"
    for kind in $(echo "$BACKUP_KINDS" | tr ',' ' '); do
      echo "backup_last_success_timestamp_seconds{kind=\"$kind\"} $now"
    done
    if [ -n "${BASE_BACKUP_TIMESTAMP_CMD:-}" ]; then
      base=$(sh -c "$BASE_BACKUP_TIMESTAMP_CMD")
      echo "backup_last_success_timestamp_seconds{kind=\"base\"} $base"
    fi
  } >"$tmp"
  mv "$tmp" "$TEXTFILE_DIR/backup.prom"  # atomic for the collector
}

once() {
  for db in $BACKUP_DATABASES; do
    target=$(dump_name "$db")
    log info "dumping $db"
    pg_dump --format=custom --no-owner --dbname="$db" | rclone rcat "backup:$target"
    rclone delete --min-age "${BACKUP_RETENTION_DAYS}d" "backup:$BACKUP_PREFIX/$db/"
  done
  write_metrics
  log info "backup complete"
}

seconds_until() {
  now=$(date -u +%s)
  at=$(date -u -d "$(date -u +%Y-%m-%d) $1:00" +%s 2>/dev/null ||
    date -u -D '%Y-%m-%d %H:%M:%S' -d "$(date -u +%Y-%m-%d) $1:00" +%s)
  [ "$at" -gt "$now" ] || at=$((at + 86400))
  echo $((at - now))
}

daily() {
  while true; do
    remaining=$(seconds_until "$BACKUP_AT")
    while [ "$remaining" -gt 0 ]; do
      touch "$HEARTBEAT"
      step=$((remaining < 30 ? remaining : 30))
      sleep "$step"
      remaining=$((remaining - step))
    done
    touch "$HEARTBEAT"
    once || log error "backup failed"  # BackupMissing alerts; the loop goes on
  done
}

health() {
  [ -f "$HEARTBEAT" ] || exit 1
  age=$(($(date -u +%s) - $(date -u -r "$HEARTBEAT" +%s)))
  # a running backup may take a while; the loop beats every 30 s otherwise
  [ "$age" -lt 7200 ]
}

case "${1:-daily}" in
  daily) daily ;;
  once) once ;;
  latest) latest "$2" ;;
  fetch) rclone cat "backup:$(latest "$2")" >"$3" ;;
  health) health ;;
  *) echo "usage: backup.sh daily|once|latest <db>|fetch <db> <out>|health" >&2; exit 2 ;;
esac

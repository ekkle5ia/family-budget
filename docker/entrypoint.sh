#!/bin/sh
# Start as root just long enough to make /data writable, then run the app as PUID:PGID
# (Unraid convention: 99:100 = nobody:users), so appdata files are owned sensibly.
set -e
PUID="${PUID:-99}"
PGID="${PGID:-100}"

if [ "$(id -u)" = "0" ]; then
  mkdir -p /data
  if [ "$(stat -c %u:%g /data)" != "$PUID:$PGID" ]; then
    echo "entrypoint: setting owner of /data to $PUID:$PGID"
    chown -R "$PUID:$PGID" /data
  fi
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi

# Already running as a non-root user (e.g. --user was given): just check we can write.
if ! touch /data/.write-test 2>/dev/null; then
  echo "entrypoint: ERROR: /data is not writable by uid $(id -u). Fix the appdata folder permissions." >&2
  exit 1
fi
rm -f /data/.write-test
exec "$@"

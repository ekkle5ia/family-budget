#!/bin/bash
# Family Budget - one-shot installer for Unraid.
# Paste into the Unraid terminal. It asks for the passwords locally (nothing is sent anywhere
# except to Gmail by the app itself), writes the Docker template, starts the container and
# runs the first Gmail check.
set -euo pipefail

IMAGE="${IMAGE:-ghcr.io/ekkle5ia/family-budget:latest}"
NAME="${NAME:-family-budget}"
PORT="${PORT:-8085}"
APPDATA="${APPDATA:-/mnt/user/appdata/family-budget}"
TEMPLATE_DIR="${TEMPLATE_DIR:-/boot/config/plugins/dockerMan/templates-user}"
IMPORT_SINCE="${IMPORT_SINCE:-2026-11-25}"
TZ_VALUE="${TZ_VALUE:-Asia/Jakarta}"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\n\033[31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/"/\&quot;/g'; }

command -v docker >/dev/null || fail "docker not found. Run this on the Unraid server."

if docker ps -a --format '{{.Names}}' | grep -qx "$NAME"; then
  fail "a container called '$NAME' already exists. Remove it in the Docker tab first, or edit it there."
fi

say "Family Budget installer"
echo "Image: $IMAGE"
echo "Web UI: port $PORT · data: $APPDATA"

# ---- questions (typed here, never shown on screen for passwords) ----
read -r -s -p "Household password (for logging in to the app): " APP_PASSWORD; echo
[ -n "$APP_PASSWORD" ] || fail "household password can't be empty"
read -r -s -p "Repeat household password: " APP_PASSWORD2; echo
[ "$APP_PASSWORD" = "$APP_PASSWORD2" ] || fail "passwords don't match"
read -r -p "Gmail address that receives myBCA emails (Enter to skip): " IMAP_USER
IMAP_PASSWORD=""
if [ -n "$IMAP_USER" ]; then
  read -r -s -p "Gmail app password (16 characters, spaces are fine): " IMAP_PASSWORD; echo
  IMAP_PASSWORD="${IMAP_PASSWORD// /}"
  [ ${#IMAP_PASSWORD} -eq 16 ] || echo "  (note: Google app passwords are 16 letters; got ${#IMAP_PASSWORD})"
fi

read -r -s -p "Anthropic API key for AI category suggestions (optional, Enter to skip): " ANTHROPIC_API_KEY; echo

# ---- pull image ----
say "Downloading the app image…"
[ "${SKIP_PULL:-0}" = 1 ] || docker pull "$IMAGE" || fail "could not download $IMAGE. Is the package set to Public on GitHub?"

# ---- template (so the container shows up and can be edited in the Docker tab) ----
say "Writing the Unraid template…"
mkdir -p "$TEMPLATE_DIR" "$APPDATA"
cat > "$TEMPLATE_DIR/my-$NAME.xml" <<XML
<?xml version="1.0"?>
<Container version="2">
  <Name>$NAME</Name>
  <Repository>$IMAGE</Repository>
  <Registry>https://github.com/ekkle5ia/family-budget/pkgs/container/family-budget</Registry>
  <Network>bridge</Network>
  <MyIP/>
  <Shell>sh</Shell>
  <Privileged>false</Privileged>
  <Support>https://github.com/ekkle5ia/family-budget</Support>
  <Project>https://github.com/ekkle5ia/family-budget</Project>
  <Overview>Family budget tracker. Records expenses from myBCA notification emails (read from Gmail) and manual entries, with merchant categorisation rules and monthly reports.</Overview>
  <Category>Productivity: Tools:</Category>
  <WebUI>http://[IP]:[PORT:8000]/</WebUI>
  <TemplateURL/>
  <Icon/>
  <ExtraParams>--restart unless-stopped</ExtraParams>
  <PostArgs/>
  <Config Name="Web UI port" Target="8000" Default="8085" Mode="tcp" Description="Port to open the app on" Type="Port" Display="always" Required="true" Mask="false">$PORT</Config>
  <Config Name="App data" Target="/data" Default="/mnt/user/appdata/family-budget" Mode="rw" Description="Database and settings. Back up this folder." Type="Path" Display="always" Required="true" Mask="false">$(xml "$APPDATA")</Config>
  <Config Name="Household password" Target="APP_PASSWORD" Default="" Mode="" Description="The shared password the family uses to log in." Type="Variable" Display="always" Required="true" Mask="true">$(xml "$APP_PASSWORD")</Config>
  <Config Name="Gmail address" Target="IMAP_USER" Default="" Mode="" Description="Personal Gmail that receives myBCA notifications. Empty disables email reading." Type="Variable" Display="always" Required="false" Mask="false">$(xml "$IMAP_USER")</Config>
  <Config Name="Gmail app password" Target="IMAP_PASSWORD" Default="" Mode="" Description="16-character Google app password." Type="Variable" Display="always" Required="false" Mask="true">$(xml "$IMAP_PASSWORD")</Config>
  <Config Name="Anthropic API key (optional)" Target="ANTHROPIC_API_KEY" Default="" Mode="" Description="Enables AI-suggested categories for new merchants. Only merchant names are sent." Type="Variable" Display="always" Required="false" Mask="true">$(xml "$ANTHROPIC_API_KEY")</Config>
  <Config Name="Import emails since" Target="IMPORT_SINCE" Default="2026-11-25" Mode="" Description="First run imports BCA emails from this date (YYYY-MM-DD)." Type="Variable" Display="always" Required="false" Mask="false">$IMPORT_SINCE</Config>
  <Config Name="Check every (minutes)" Target="POLL_MINUTES" Default="60" Mode="" Description="How often to check Gmail." Type="Variable" Display="advanced" Required="false" Mask="false">60</Config>
  <Config Name="Allowed senders" Target="ALLOWED_SENDERS" Default="bca@bca.co.id" Mode="" Description="Only emails from these addresses are read." Type="Variable" Display="advanced" Required="false" Mask="false">bca@bca.co.id</Config>
  <Config Name="AI look-ups per day" Target="AI_DAILY_LIMIT" Default="30" Mode="" Description="Cost guard: maximum merchant look-ups per day." Type="Variable" Display="advanced" Required="false" Mask="false">30</Config>
  <Config Name="Timezone" Target="TZ" Default="Asia/Jakarta" Mode="" Description="" Type="Variable" Display="advanced" Required="false" Mask="false">$TZ_VALUE</Config>
  <Config Name="PUID" Target="PUID" Default="99" Mode="" Description="" Type="Variable" Display="advanced" Required="false" Mask="false">99</Config>
  <Config Name="PGID" Target="PGID" Default="100" Mode="" Description="" Type="Variable" Display="advanced" Required="false" Mask="false">100</Config>
</Container>
XML
chmod 600 "$TEMPLATE_DIR/my-$NAME.xml"

# ---- container (same settings the Docker tab would use) ----
say "Starting the container…"
ENV_FILE="$(mktemp)"; trap 'rm -f "$ENV_FILE"' EXIT
chmod 600 "$ENV_FILE"
{
  printf 'APP_PASSWORD=%s\n' "$APP_PASSWORD"
  printf 'IMAP_USER=%s\n' "$IMAP_USER"
  printf 'IMAP_PASSWORD=%s\n' "$IMAP_PASSWORD"
  printf 'ANTHROPIC_API_KEY=%s\n' "$ANTHROPIC_API_KEY"
} > "$ENV_FILE"
docker run -d --name "$NAME" --net bridge --restart unless-stopped \
  -e TZ="$TZ_VALUE" -e HOST_OS=Unraid -e HOST_HOSTNAME="$(hostname)" -e HOST_CONTAINERNAME="$NAME" \
  -e IMPORT_SINCE="$IMPORT_SINCE" -e POLL_MINUTES=60 -e ALLOWED_SENDERS=bca@bca.co.id -e PUID=99 -e PGID=100 -e AI_DAILY_LIMIT=30 \
  --env-file "$ENV_FILE" \
  -l net.unraid.docker.managed=dockerman -l "net.unraid.docker.webui=http://[IP]:[PORT:8000]/" \
  -p "$PORT:8000/tcp" -v "$APPDATA:/data:rw" \
  "$IMAGE" >/dev/null

printf 'Waiting for the app to start'
for _ in $(seq 1 30); do
  if curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then echo " ✓"; break; fi
  printf '.'; sleep 2
done
curl -fs "http://127.0.0.1:$PORT/healthz" >/dev/null || { docker logs --tail 30 "$NAME"; fail "the app didn't start (logs above)"; }

# ---- first Gmail check ----
if [ -n "$IMAP_USER" ]; then
  say "Running the first Gmail check (can take a minute)…"
  JAR="$(mktemp)"; trap 'rm -f "$ENV_FILE" "$JAR"' EXIT
  curl -fs -c "$JAR" -o /dev/null --data-urlencode "password=$APP_PASSWORD" "http://127.0.0.1:$PORT/login"
  RESULT="$(curl -s -b "$JAR" -L -d "" "http://127.0.0.1:$PORT/settings/email/check" \
            | grep -o 'class="flash[^"]*"[^>]*>[^<]*' | sed 's/.*>//' || true)"
  echo "  ${RESULT:-No result shown. Open Settings → Email in the app.}"
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
say "Done. Open http://${IP:-<unraid-ip>}:$PORT and log in with your household password."
echo "The container is in the Docker tab as '$NAME'; edit settings there any time."
echo "Back up $APPDATA with the Appdata Backup plugin."

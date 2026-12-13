#!/usr/bin/env bash
set -euo pipefail

component=${1:?backend or frontend is required}
environment=${2:?staging or production is required}
image=${3:?an immutable image is required}
expected_frontend=${4:-}
if [[ -n "$expected_frontend" ]]; then
  [[ "$component" == backend ]]
  [[ "$expected_frontend" == ghcr.io/vitaliilatysh/quizproject-web@sha256:* ]]
  [[ "${expected_frontend#ghcr.io/vitaliilatysh/quizproject-web@sha256:}" =~ ^[0-9a-f]{64}$ ]]
fi
case "$component" in
  backend) repository=ghcr.io/vitaliilatysh/quizproject; service=api ;;
  frontend) repository=ghcr.io/vitaliilatysh/quizproject-web; service=web ;;
  *) echo 'Unknown deployment component.' >&2; exit 1 ;;
esac
[[ "$environment" == staging || "$environment" == production ]]
[[ "$image" == "$repository@sha256:"* ]]
[[ "${image#"$repository@sha256:"}" =~ ^[0-9a-f]{64}$ ]]
base=$(realpath -e "${QUIZ_DEPLOY_ROOT:-/opt/quizproject}")
root="$base/$environment/$component"
directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
[[ "$directory" == "$root/releases/"* && "${directory#"$root/releases/"}" != */* ]]
[[ -r "$root/.env" && ! -L "$root/.env" ]]
# Do not allow local users to read database/JWT credentials.
mode=$(stat -c '%a' "$root/.env")
(( (8#$mode & 077) == 0 ))
project="quizproject-$environment-$component"
if [[ -e "$root/.compose-project" || -L "$root/.compose-project" ]]; then
  [[ "$component" == backend && "$environment" == production ]]
  [[ -f "$root/.compose-project" && ! -L "$root/.compose-project" ]]
  project_mode=$(stat -c '%a' "$root/.compose-project")
  (( (8#$project_mode & 077) == 0 ))
  project=$(cat "$root/.compose-project")
  [[ "$project" == quizproject ]]
fi

# The backend runs its own MySQL unless the Droplet opted into a managed one.
profiles=''
database_mode=local
if [[ "$component" == backend ]]; then
  profiles=local-database
  if grep -qxE "DATABASE_MODE=(managed|'managed'|\"managed\")" "$root/.env"; then
    grep -qE "^DB_HOST=(['\"]?)[A-Za-z0-9][A-Za-z0-9.-]*\\1$" "$root/.env" || {
      echo 'DATABASE_MODE=managed requires DB_HOST in the backend .env.' >&2
      exit 1
    }
    profiles=''
    database_mode=managed
  fi
  # Exporting COMPOSE_PROFILES below overrides one set in .env, so keep the
  # operator's optional profiles (for example metrics) alongside ours.
  extra=$(sed -n "s/^COMPOSE_PROFILES=['\"]\{0,1\}\([A-Za-z0-9_,-]*\)['\"]\{0,1\}$/\1/p" "$root/.env" | tail -n 1)
  [[ -z "$extra" ]] || profiles=${profiles:+$profiles,}$extra
fi

# GitHub concurrency is per repository; this lock also serializes backend and
# frontend jobs on the host. Both copies use the same environment-level lock.
exec 9>"$base/$environment/.deploy.lock"
flock --exclusive --wait 600 9
if [[ -n "$expected_frontend" ]]; then
  active_frontend=$(sed -n 's/^APP_IMAGE=//p' "$base/$environment/frontend/current/image.env")
  if [[ "$active_frontend" != "$expected_frontend" ]]; then
    echo 'Frontend changed after browser verification; retry against the current pair.' >&2
    exit 1
  fi
fi
previous=''
if [[ -e "$root/current" || -L "$root/current" ]]; then
  [[ -L "$root/current" ]]
  previous=$(realpath -e "$root/current")
  [[ "$previous" == "$root/releases/"* && "$previous" != "$directory" ]]
fi
umask 077
image_file=$(mktemp "$directory/.image.XXXXXXXX")
printf 'APP_IMAGE=%s\nDEPLOY_ENV=%s\n' "$image" "$environment" > "$image_file"
mv -Tf -- "$image_file" "$directory/image.env"
compose() {
  local release_dir=$1
  shift
  env -u APP_IMAGE -u DEPLOY_ENV -u DOCKER_HOST -u DOCKER_CONTEXT \
    -u DOCKER_TLS -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
    COMPOSE_PROFILES="$profiles" \
    docker --host=unix:///var/run/docker.sock compose --project-name "$project" \
    --env-file "$root/.env" --env-file "$release_dir/image.env" \
    --file "$release_dir/compose.yaml" "$@"
}
rollback() {
  if [[ -n "$previous" && "$database_mode" == managed ]] &&
     ! grep -q 'profiles: \[local-database\]' "$previous/compose.yaml"; then
    # Releases from before managed MySQL always connect to the on-host
    # database, which no longer holds current data after the cutover.
    echo 'The previous release predates managed MySQL; not rolling back to it.' >&2
  elif [[ -n "$previous" ]]; then
    echo 'Restoring the previous image and deployment configuration.' >&2
    compose "$previous" up --detach --wait --wait-timeout 180 || {
      echo 'Rollback failed; inspect the services on the Droplet.' >&2
      return 1
    }
  else
    echo 'First deployment failed; no previous release exists. Data volumes are preserved.' >&2
  fi
}

# Quiet validation must not print the resolved database/JWT environment.
compose "$directory" config --quiet
compose "$directory" pull "$service"
trap 'trap - HUP INT TERM; rollback; exit 1' HUP INT TERM
if ! compose "$directory" up --detach --wait --wait-timeout 180; then
  rollback
  exit 1
fi
trap - HUP INT TERM
ln -s "$directory" "$root/.current-$(basename -- "$directory")"
mv -Tf -- "$root/.current-$(basename -- "$directory")" "$root/current"
compose "$directory" ps
echo "Deployed $component to $environment: $image"

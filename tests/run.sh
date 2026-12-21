#!/bin/bash
set +x
set -euo pipefail
umask 077
ulimit -c 0
if [[ $OSTYPE != linux* || $EUID != 0 || ! -d /opt/mocmail ]]; then
    echo 'Run with sudo on the mail server only.' >&2
    exit 2
fi
cd -- "$(dirname -- "$0")"
runner_home=$(getent passwd "${SUDO_UID:-$EUID}" | cut -d: -f6)
[[ -n $runner_home ]] || exit 2
# Read only trusted install names from tests/local.env, including the optional
# webmail hostname. Don't inherit a different destination for webmail passwords.
local_setting() {
    local file=local.env key=$1 value
    if [[ ! -f $file || -L $file ]]; then
        echo "Missing tests/local.env with MOC_HOST and MOC_DOMAIN for this install." >&2
        exit 2
    fi
    [[ $(grep -c "^$key=" "$file" || true) == 1 ]] || { echo "Need one $key in tests/local.env" >&2; exit 2; }
    value=$(grep "^$key=" "$file")
    value=${value#"$key="}
    [[ $value =~ ^[a-zA-Z0-9.-]+$ ]] || { echo "Unusable $key in tests/local.env" >&2; exit 2; }
    export "$key=$value"
}
local_setting MOC_HOST
local_setting MOC_DOMAIN
unset MOC_WEBMAIL_HOST
if grep -q '^MOC_WEBMAIL_HOST=' local.env; then
    local_setting MOC_WEBMAIL_HOST
fi
root_file() {
    if [[ ! -f $1 || -L $1 || ! $(stat -c %u:%a "$1") =~ ^0:[46]00$ ]]; then
        echo "Missing or unsafe secrets file: $1" >&2
        exit 2
    fi
}
load_password() {
    local file=$1 name=$2 value
    root_file "$file"
    value=$(<"$file")
    [[ -n $value && $value != *$'\n'* && $value != *$'\r'* ]] || exit 2
    export "$name=$value"
}
load_password /root/mocmail-host-password MOC_HOST_PASSWORD
load_password /root/mocmail-t8a MOC_T8A_PASSWORD
load_password /root/mocmail-t8b MOC_T8B_PASSWORD
# One KEY='value' line from the install's secrets file. Never printed.
load_setting() {
    local file=/opt/mocmail/secrets.env key=$1 name=$2 value
    root_file "$file"
    [[ $(grep -c "^$key=" "$file" || true) == 1 ]] || { echo "Need one $key" >&2; exit 2; }
    value=$(grep "^$key=" "$file")
    value=${value#"$key="}
    [[ $value == \'*\' ]] && value=${value:1:${#value}-2}
    [[ -n $value && $value != *[\'$'\n'$'\r']* ]] || exit 2
    export "$name=$value"
}
load_setting STALWART_ADMIN_USER MOC_STALWART_USER
load_setting STALWART_ADMIN_SECRET MOC_STALWART_SECRET
# Stalwart's admin API and the front's database have no public route. The
# attack tests read the blocked-address list and the sign-in counts there.
stalwart=$(docker ps -q --filter label=com.docker.compose.project=mocmail \
    --filter label=com.docker.compose.service=stalwart)
address=$(docker inspect -f '{{with index .NetworkSettings.Networks "mocmail_moc"}}{{.IPAddress}}{{end}}' "$stalwart")
[[ $address =~ ^10\.213\.71\.[0-9]+$ ]] || { echo 'Stalwart address not found' >&2; exit 2; }
export MOC_STALWART_URL="http://$address:8080"
MOC_FRONT_DB="$(docker volume inspect -f '{{.Mountpoint}}' mocmail_front-data)/front.sqlite3"
[[ -f $MOC_FRONT_DB ]] || { echo 'Front database not found' >&2; exit 2; }
export MOC_FRONT_DB
unset PYTEST_ADDOPTS PYTEST_PLUGINS
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
if (( $# == 0 )); then
    set -- .
fi
# Accept paths relative to the checkout or to this directory.
paths=()
for path in "$@"; do
    path=${path#./}
    if [[ $path == tests || $path == tests/ ]]; then
        path=.
    fi
    paths+=("${path#tests/}")
done
exec "$runner_home/moc-venv/bin/python" -IB -m pytest -c pytest.ini -p pytest_httpx \
    -p no:cacheprovider -p no:logging --assert=plain --show-capture=no -v -- "${paths[@]}"

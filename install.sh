#!/usr/bin/env bash
set -Eeuo pipefail

APP_NAME="Speed Audit RU"
APP_VERSION="1.5.0"
INSTALL_DIR="/opt/speed-audit-ru"
AUDIT_TARGET="${INSTALL_DIR}/speed-audit-ru"
BIN_TARGET="/usr/local/bin/speed-audit-ru"
CONFIG_DIR="/etc/speed-audit-ru"
CONFIG_FILE="${CONFIG_DIR}/speed-audit-ru.conf"
RAW_BASE_URL_DEFAULT="https://raw.githubusercontent.com/MALYSHVIP/speed-audit-RU/main"
LIBRESPEED_VERSION="1.0.13"
LIBRESPEED_SERVERS_URL_DEFAULT="https://librespeed.org/backend-servers/servers.php"
LIBRESPEED_SERVER_IDS_DEFAULT=""
HTTP_PROBE_URLS_DEFAULT="https://speedtest.selectel.ru/100MB https://mirror.yandex.ru/ubuntu/ls-lR.gz https://speed.cloudflare.com/__down?bytes=33554432 https://lil2-gra.speedtest.network.ovh.net/files/100Mb.dat https://cachefly.cachefly.net/100mb.test"

CLI_TARGET="/usr/local/bin/librespeed-cli"
RUN_OPTIONS=()
FORCE_INSTALL=0
CHECK_ONLY=0
CONFIG_UPDATE=0
if [[ -n "${SPEED_AUDIT_LIBRESPEED_SERVER_IDS+x}${SPEED_AUDIT_LIBRESPEED_IP_VERSION+x}${SPEED_AUDIT_LIBRESPEED_SERVERS_URL+x}${SPEED_AUDIT_HTTP_PROBE_URLS+x}${SPEED_AUDIT_NET_SAMPLES+x}" ]]; then
  CONFIG_UPDATE=1
fi
NETWORK_SAMPLES="${SPEED_AUDIT_NET_SAMPLES:-3}"
LIBRESPEED_SERVER_IDS="${SPEED_AUDIT_LIBRESPEED_SERVER_IDS:-${LIBRESPEED_SERVER_IDS_DEFAULT}}"
LIBRESPEED_IP_VERSION="${SPEED_AUDIT_LIBRESPEED_IP_VERSION:-4}"
RAW_BASE_URL="${SPEED_AUDIT_RAW_BASE_URL:-${RAW_BASE_URL_DEFAULT}}"
LIBRESPEED_SERVERS_URL="${SPEED_AUDIT_LIBRESPEED_SERVERS_URL:-${LIBRESPEED_SERVERS_URL_DEFAULT}}"
HTTP_PROBE_URLS="${SPEED_AUDIT_HTTP_PROBE_URLS:-${HTTP_PROBE_URLS_DEFAULT}}"

command_exists() {
  command -v "$1" >/dev/null 2>&1
}

log() {
  printf '[%s] %s\n' "${APP_NAME}" "$1"
}

require_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    echo "Запустите установщик от root: sudo bash install.sh" >&2
    exit 1
  fi
}

parse_args() {
  while (($# > 0)); do
    case "$1" in
      --force-install)
        FORCE_INSTALL=1
        ;;
      --check-only)
        CHECK_ONLY=1
        ;;
      --quick|--extended)
        RUN_OPTIONS+=("$1")
        ;;
      --net-timeout=*)
        if [[ ! "${1#*=}" =~ ^[1-9][0-9]{1,2}$ ]] || (( ${1#*=} < 30 || ${1#*=} > 600 )); then
          echo 'Лимит сети от 30 до 600 секунд' >&2
          exit 1
        fi
        RUN_OPTIONS+=("$1")
        ;;
      --ru-node)
        ;;
      --librespeed-server-ids=*)
        LIBRESPEED_SERVER_IDS="${1#*=}"
        SPEED_AUDIT_LIBRESPEED_SERVER_IDS="$LIBRESPEED_SERVER_IDS"
        CONFIG_UPDATE=1
        ;;
      --librespeed-ip-version=*)
        LIBRESPEED_IP_VERSION="${1#*=}"
        SPEED_AUDIT_LIBRESPEED_IP_VERSION="$LIBRESPEED_IP_VERSION"
        CONFIG_UPDATE=1
        ;;
      --samples=*)
        NETWORK_SAMPLES="${1#*=}"
        SPEED_AUDIT_NET_SAMPLES="$NETWORK_SAMPLES"
        CONFIG_UPDATE=1
        ;;
      --help|-h)
        cat <<'EOF_HELP'
Использование:
  curl -fsSL https://raw.githubusercontent.com/MALYSHVIP/speed-audit-RU/main/install.sh | sudo bash

Опции:
  --check-only                     Не устанавливать пакеты, а только запустить проверку.
  --quick | --extended             Быстрая или расширенная проверка без изменения настроек.
  --net-timeout=30..600            Лимит сетевой части в секундах для этого запуска.
  --force-install                  Перекачать локальный скрипт проверки и заново сверить установку.
  --librespeed-server-ids=ID1,ID2  Задать список LibreSpeed server ID через запятую.
  --librespeed-ip-version=4|6      Версия IP для LibreSpeed.
  --samples=1..5                  Число успешных замеров (по умолчанию 3).
  --ru-node                        Совместимость со старой командой; режим RU включен по умолчанию.
  --help                           Показать эту справку.

Переменные окружения:
  SPEED_AUDIT_RAW_BASE_URL            Базовый raw URL для install.sh и bin/.
  SPEED_AUDIT_LOCAL_SCRIPT_SOURCE     Локальный путь до bin/speed-audit-ru для отладки.
  SPEED_AUDIT_LIBRESPEED_SERVER_IDS   Список LibreSpeed server ID через запятую.
  SPEED_AUDIT_LIBRESPEED_SERVERS_URL  URL списка LibreSpeed серверов.
  SPEED_AUDIT_LIBRESPEED_IP_VERSION   Версия IP для LibreSpeed: 4 или 6.
  SPEED_AUDIT_HTTP_PROBE_URLS         Пробные HTTP URL для резервного режима.
  SPEED_AUDIT_NET_SAMPLES             Число успешных замеров: 1..5 (по умолчанию 3).
EOF_HELP
        exit 0
        ;;
      *)
        echo "Неизвестный аргумент: $1" >&2
        exit 1
        ;;
    esac
    shift
  done
}

resolve_local_script_source() {
  local local_override="${SPEED_AUDIT_LOCAL_SCRIPT_SOURCE:-}"
  local script_dir candidate

  if [[ -n "${local_override}" && -f "${local_override}" ]]; then
    printf '%s\n' "${local_override}"
    return 0
  fi

  if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
    script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    candidate="${script_dir}/bin/speed-audit-ru"
    if [[ -f "${candidate}" ]]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  fi

  return 1
}

download_audit_script() {
  local target="$1" local_source raw_url temporary_file version
  mkdir -p "$(dirname "${target}")"
  temporary_file="$(mktemp "$(dirname "${target}")/.speed-audit-ru.XXXXXX")"
  if local_source="$(resolve_local_script_source)"; then
    log "Беру локальный скрипт проверки из ${local_source}."
    if ! cp "${local_source}" "${temporary_file}"; then rm -f "${temporary_file}"; return 1; fi
  else
    raw_url="${RAW_BASE_URL}/bin/speed-audit-ru?v=${APP_VERSION}"
    log "Загружаю скрипт проверки ${APP_VERSION}."
    if ! curl -fsSL --connect-timeout 5 --max-time 25 --retry 2 --retry-max-time 60 \
      "${raw_url}" -o "${temporary_file}"; then
      rm -f "${temporary_file}"
      printf 'Не удалось загрузить обновление с GitHub. Проверьте исходящий HTTPS-доступ.\n' >&2
      return 1
    fi
  fi
  version="$(sed -n 's/^APP_VERSION="\([^"]*\)"$/\1/p' "${temporary_file}")"
  if ! bash -n "${temporary_file}" || [[ "${version}" != "${APP_VERSION}" ]]; then
    rm -f "${temporary_file}"
    printf 'Обновление отклонено: неверный формат скрипта или версия.\n' >&2
    return 1
  fi
  chmod 0755 "${temporary_file}"
  mv -f "${temporary_file}" "${target}"
}

safe_apt_update() {
  apt-get update
}

install_packages_if_needed() {
  local packages=("$@")

  if ((${#packages[@]} == 0)); then
    return 0
  fi

  safe_apt_update
  log "Устанавливаю системные зависимости: ${packages[*]}"
  apt-get install -y "${packages[@]}"
}

ensure_runtime_packages() {
  local packages=()

  export DEBIAN_FRONTEND=noninteractive

  if ! command_exists free || ! command_exists uptime; then packages+=("procps"); fi
  if ! command_exists curl; then
    packages+=("curl")
  fi
  if ! command_exists jq; then
    packages+=("jq")
  fi
  if ! command_exists timeout || ! command_exists sha256sum; then
    packages+=("coreutils")
  fi
  if ! command_exists ping; then packages+=("iputils-ping"); fi
  if ! command_exists flock; then packages+=("util-linux"); fi
  if ! command_exists tar; then
    packages+=("tar")
  fi
  if ! dpkg -s ca-certificates >/dev/null 2>&1; then
    packages+=("ca-certificates")
  fi

  install_packages_if_needed "${packages[@]}"
}

librespeed_asset_name() {
  case "$(dpkg --print-architecture)" in
    amd64)
      printf 'linux_amd64\n'
      ;;
    arm64)
      printf 'linux_arm64\n'
      ;;
    armhf)
      printf 'linux_armv7\n'
      ;;
    i386)
      printf 'linux_386\n'
      ;;
    *)
      return 1
      ;;
  esac
}

# Pinned from https://github.com/librespeed/speedtest-cli/releases/download/v1.0.13/checksums.txt
librespeed_sha256() {
  case "$1" in
    linux_amd64) echo 33f2278a6ae16e83dc80f38a16aa8689b0b315530ce30ccb6de7968a2bf7527a ;;
    linux_arm64) echo 3f59e01ea03626168a0ff3d6f3371a38c054267ee500a5f9a644d3fe28ceed69 ;;
    linux_armv7) echo 36e787a3f2ad3c7540fb284675bbf516f7796ddb6ebb023d2f627dba14c586b6 ;;
    linux_386)   echo d9c67aee6a560091e099aa9518e7314a339a10d600621705158805a253a06ce2 ;;
    *) return 1 ;;
  esac
}

cli_ready() {
  local output
  output="$("$1" --version 2>/dev/null)" || return 1
  [[ "${output%%$'\n'*} " == *"v${LIBRESPEED_VERSION} "* ]]
}

prepare_librespeed() {
  local suffix archive digest url
  if command_exists librespeed-cli && cli_ready librespeed-cli; then return 0; fi
  suffix="$(librespeed_asset_name)" || { echo 'Неподдерживаемая архитектура' >&2; return 1; }
  archive="librespeed-cli_${LIBRESPEED_VERSION}_${suffix}.tar.gz"
  digest="$(librespeed_sha256 "$suffix")" || return 1
  url="https://github.com/librespeed/speedtest-cli/releases/download/v${LIBRESPEED_VERSION}/$archive"
  log "Проверяю архив LibreSpeed CLI ${LIBRESPEED_VERSION}."
  curl -fsSL --proto '=https' --connect-timeout 5 --max-time 60 --retry 2 --retry-max-time 90 "$url" -o "$stage/$archive" || return 1
  if ! (cd "$stage" && printf '%s  %s\n' "$digest" "$archive" | sha256sum -c -); then
    echo 'Установка отменена. SHA-256 архива LibreSpeed не совпадает.' >&2
    return 1
  fi
  tar -xzf "$stage/$archive" -C "$stage" librespeed-cli || return 1
  [[ -f "$stage/librespeed-cli" && ! -L "$stage/librespeed-cli" ]] || return 1
  chmod 0755 "$stage/librespeed-cli" || return 1
  cli_ready "$stage/librespeed-cli"
}

# Keep comments and unknown settings. Only rewrite keys explicitly passed on update.
write_runtime_config() {
  local dest="${1:-$CONFIG_FILE}" temp line key
  local -A changes=()
  [[ "$LIBRESPEED_SERVER_IDS" =~ ^([0-9]+(,[0-9]+)*)?$ ]] || { echo 'Некорректный список server ID' >&2; return 1; }
  [[ "$LIBRESPEED_IP_VERSION" == 4 || "$LIBRESPEED_IP_VERSION" == 6 ]] || { echo 'Версия IP должна быть 4 или 6' >&2; return 1; }
  [[ "$NETWORK_SAMPLES" =~ ^[1-5]$ ]] || { echo 'Число замеров должно быть от 1 до 5' >&2; return 1; }
  if [[ -f "$CONFIG_FILE" ]]; then
    (( CONFIG_UPDATE )) || return 0
    for key in SPEED_AUDIT_LIBRESPEED_SERVER_IDS SPEED_AUDIT_LIBRESPEED_IP_VERSION \
        SPEED_AUDIT_LIBRESPEED_SERVERS_URL SPEED_AUDIT_HTTP_PROBE_URLS SPEED_AUDIT_NET_SAMPLES; do
      if [[ -v "$key" ]]; then changes[$key]="${!key}"; fi
    done
  else
    changes[SPEED_AUDIT_NET_BACKEND]=librespeed
    changes[SPEED_AUDIT_LIBRESPEED_SERVER_IDS]="$LIBRESPEED_SERVER_IDS"
    changes[SPEED_AUDIT_LIBRESPEED_IP_VERSION]="$LIBRESPEED_IP_VERSION"
    changes[SPEED_AUDIT_LIBRESPEED_SERVERS_URL]="$LIBRESPEED_SERVERS_URL"
    changes[SPEED_AUDIT_HTTP_PROBE_URLS]="$HTTP_PROBE_URLS"
    changes[SPEED_AUDIT_NET_SAMPLES]="$NETWORK_SAMPLES"
  fi
  mkdir -p "$(dirname "$dest")"
  temp="$(mktemp "$dest.tmp.XXXXXX")"
  {
    if [[ -f "$CONFIG_FILE" ]]; then
      while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?(SPEED_AUDIT_[A-Z_]+)= ]]; then
          key="${BASH_REMATCH[2]}"
          if [[ -v "changes[$key]" ]]; then continue; fi
        fi
        printf '%s\n' "$line"
      done < "$CONFIG_FILE"
    fi
    for key in "${!changes[@]}"; do printf '%s=%q\n' "$key" "${changes[$key]}"; done
  } > "$temp"
  if ! bash -n "$temp" || ! mv -f "$temp" "$dest"; then
    rm -f -- "$temp"
    return 1
  fi
}

# Each change is an atomic rename within the destination filesystem. A backup
# survives until the final readiness check, including the previous symlink.
replace_target() {
  local src="$1" target="$2" mode="$3" tmp
  [[ ! -d "$target" ]] || { echo "Ожидался файл $target" >&2; return 1; }
  tmp="$(mktemp -d "$(dirname "$target")/.speed-audit.XXXXXX")"
  temp_dirs+=("$tmp")
  if [[ -e "$target" || -L "$target" ]]; then cp -pP "$target" "$tmp/prev"; fi
  if [[ "$mode" == link ]]; then ln -s "$src" "$tmp/new"
  else install -m "$mode" "$src" "$tmp/new"; fi
  targets+=("$target")
  mv -f "$tmp/new" "$target"
}

finish_install() {
  local rc=$? i tmp
  trap - EXIT INT TERM HUP
  set +e
  if (( ! finished )); then
    log 'Установка прервана. Сохраняю предыдущую версию.'
    for ((i=${#targets[@]}-1; i>=0; i--)); do
      tmp="${temp_dirs[i]}"
      if [[ -e "$tmp/prev" || -L "$tmp/prev" ]]; then
        mv -f "$tmp/prev" "${targets[i]}" || { echo "Резервная копия осталась в $tmp" >&2; temp_dirs[i]=''; }
      else
        rm -f -- "${targets[i]}"
      fi
    done
  fi
  for tmp in "${temp_dirs[@]}" "$stage"; do
    if [[ -n "$tmp" ]]; then rm -rf -- "$tmp"; fi
  done
  exit "$rc"
}

install_transaction() (
  set -e
  local stage finished=0 update=1 targets=() temp_dirs=()
  umask 022
  stage="$(mktemp -d)"
  trap finish_install EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  if (( ! FORCE_INSTALL )) && runtime_ready; then update=0; fi
  if (( update )); then
    log 'Проверяю зависимости.'
    ensure_runtime_packages
  fi
  mkdir -p "$INSTALL_DIR" "$CONFIG_DIR" "$(dirname "$BIN_TARGET")"
  exec 9>"$INSTALL_DIR/.install.lock"
  flock -n 9 || { echo 'Другая установка уже работает' >&2; exit 1; }
  write_runtime_config "$stage/config"
  if (( update )); then
    download_audit_script "$stage/audit"
    prepare_librespeed
    if [[ -f "$stage/librespeed-cli" ]]; then replace_target "$stage/librespeed-cli" "$CLI_TARGET" 0755; fi
    replace_target "$stage/audit" "$AUDIT_TARGET" 0755
    replace_target "$AUDIT_TARGET" "$BIN_TARGET" link
    hash -r
  fi
  if [[ -f "$stage/config" ]]; then replace_target "$stage/config" "$CONFIG_FILE" 0600; fi
  runtime_ready || { echo 'Проверка установленной версии не прошла' >&2; exit 1; }
  finished=1
)

runtime_ready() {
  command_exists jq && command_exists curl && command_exists timeout && command_exists ping &&
    command_exists free && command_exists uptime && command_exists flock &&
    command_exists sha256sum && command_exists librespeed-cli &&
    [[ -x "${BIN_TARGET}" && "$BIN_TARGET" -ef "$AUDIT_TARGET" ]] && bash -n "${AUDIT_TARGET}" &&
    [[ "$(sed -n 's/^APP_VERSION="\([^"]*\)"$/\1/p' "${AUDIT_TARGET}")" == "${APP_VERSION}" ]] &&
    cli_ready librespeed-cli
}

run_check() {
  if [[ ! -x "${BIN_TARGET}" ]]; then
    echo "Скрипт проверки не найден: ${BIN_TARGET}" >&2
    exit 1
  fi

  if [[ -t 0 ]]; then
    exec "${BIN_TARGET}" "${RUN_OPTIONS[@]}"
  elif [[ -t 1 ]] && ( : < /dev/tty ) 2>/dev/null; then
    exec "${BIN_TARGET}" "${RUN_OPTIONS[@]}" < /dev/tty
  else
    SPEED_AUDIT_SKIP_MENU=1 exec "${BIN_TARGET}" "${RUN_OPTIONS[@]}" < /dev/null
  fi
}

main() {
  parse_args "$@"

  if [[ "${CHECK_ONLY}" -eq 1 ]]; then
    log "Запущен режим только проверки."
    run_check
  fi

  require_root
  install_transaction
  log "Запускаю итоговую проверку сервера."
  run_check
}

if [[ "${BASH_SOURCE[0]:-$0}" == "$0" ]]; then
  main "$@"
fi

#!/usr/bin/env bash
# Развёртывание и обновление приложения из GitHub на Ubuntu 22.04/24.04 или Debian 12.
#
# Токен GitHub (репозиторий приватный, нужен fine-grained токен с Contents: Read-only) хранится в файле
# /etc/shveya/deploy.env с правами 600. Создать или обновить его:  sudo bash scripts/setup-token.sh
# Скрипт сам читает этот файл, поэтому токен не нужно экспортировать вручную.
# Проверить токен и место на диске, ничего не устанавливая:  sudo bash scripts/deploy.sh --check
#
# Первая установка (когда кода на сервере ещё нет):
#   export GITHUB_TOKEN=...
#   curl -fsSL -H "Authorization: Bearer $GITHUB_TOKEN" \
#     https://raw.githubusercontent.com/Magicus2006/sewing/main/scripts/deploy.sh -o deploy.sh
#   sudo -E bash deploy.sh --domain shveya.example.com --email you@example.com \
#     --admin-phone 79001234567 --admin-name "Иван Петров"
#
# Если nginx на сервере уже работает, скрипт его не переустанавливает, не трогает ваши
# сайты и добавляет только отдельный сайт для вашего домена.
# Обновление: тот же запуск ещё раз (git pull, пересборка, миграции).
set -euo pipefail

REPO="Magicus2006/sewing"
BRANCH="main"
APP_DIR="/opt/shveya"
DOMAIN=""
EMAIL=""
TZ_NAME=""
ADMIN_PHONE=""
ADMIN_NAME="Администратор"
PORT=""
FIREWALL=0
USE_CERTBOT=1
TOUCH_NGINX=1
CHECK_ONLY=0
DEPLOY_ENV_FILE="${DEPLOY_ENV_FILE:-/etc/shveya/deploy.env}"   # здесь лежит токен GitHub
MIN_FREE_MB="${MIN_FREE_MB:-1500}"                              # меньше этого свободного места деплой не начинается

usage() {
  cat <<USAGE
Параметры:
  --domain ДОМЕН        домен сайта
  --email АДРЕС         почта для сертификата Let's Encrypt (нужна вместе с --domain)
  --timezone ЗОНА       часовой пояс цеха, по умолчанию Europe/Moscow (при обновлении берётся из .env)
  --admin-phone ТЕЛЕФОН телефон первого администратора (цифры)
  --admin-name ИМЯ      имя первого администратора
  --port ПОРТ           локальный порт приложения, по умолчанию 8000 (слушает только 127.0.0.1)
При повторном запуске параметры домена, почты, часового пояса и порта берутся из /opt/shveya/.env,
поэтому обновление выполняется без параметров: sudo -E bash scripts/deploy.sh
  --branch ВЕТКА        ветка репозитория, по умолчанию main
  --skip-nginx          не трогать nginx вообще: скрипт напечатает блок для вашей конфигурации
  --no-certbot          не выпускать сертификат (у вас свой способ получения HTTPS)
  --firewall            настроить ufw (по умолчанию не трогаем фаервол)
  --check               только проверить токен GitHub и свободное место, ничего не устанавливая
Токен и пароль берутся из переменных окружения или из файла $DEPLOY_ENV_FILE (права 600; создаётся
скриптом scripts/setup-token.sh). Переменная окружения важнее файла.
  GITHUB_TOKEN          токен для приватного репозитория (в настройках git не сохраняется)
  ADMIN_PASSWORD        пароль первого администратора (если не задан, спросим в терминале)
  MIN_FREE_MB           сколько МБ должно быть свободно перед установкой, по умолчанию 1500
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --email) EMAIL="${2:-}"; shift 2 ;;
    --timezone) TZ_NAME="${2:-}"; shift 2 ;;
    --admin-phone) ADMIN_PHONE="${2:-}"; shift 2 ;;
    --admin-name) ADMIN_NAME="${2:-}"; shift 2 ;;
    --port) PORT="${2:-}"; shift 2 ;;
    --branch) BRANCH="${2:-}"; shift 2 ;;
    --skip-nginx) TOUCH_NGINX=0; shift ;;
    --no-certbot) USE_CERTBOT=0; shift ;;
    --firewall) FIREWALL=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Неизвестный параметр: $1" >&2; usage; exit 1 ;;
  esac
done

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

# --- файл с токеном: читается как набор строк КЛЮЧ=значение и никогда не выполняется как команды ---
load_deploy_env() {
  [ -f "$DEPLOY_ENV_FILE" ] || return 0
  local mode line key value
  mode="$(stat -c %a "$DEPLOY_ENV_FILE")"
  case "$mode" in
    600|400) ;;
    *) die "файл $DEPLOY_ENV_FILE доступен другим пользователям (права $mode). Выполните: chmod 600 $DEPLOY_ENV_FILE" ;;
  esac
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line%$'\r'}"
    case "$line" in ''|'#'*) continue ;; esac
    key="${line%%=*}"
    value="${line#*=}"
    value="${value#\"}"; value="${value%\"}"; value="${value#\'}"; value="${value%\'}"
    case "$key" in
      GITHUB_TOKEN|ADMIN_PASSWORD) [ -n "${!key:-}" ] || export "$key=$value" ;;   # переменная окружения важнее файла
    esac
  done < "$DEPLOY_ENV_FILE"
}

free_mb() { # свободно МБ на разделе с каталогом $1 (если его ещё нет, берётся родительский)
  local dir="$1"
  while [ ! -d "$dir" ] && [ "$dir" != "/" ]; do dir="$(dirname "$dir")"; done
  df -Pk "$dir" | awk 'NR==2 {print int($4/1024)}'
}

check_disk() {
  local have dir lowest=""
  for dir in "$APP_DIR" /var/lib/docker; do
    [ -d "$dir" ] || [ "$dir" = "$APP_DIR" ] || continue
    have="$(free_mb "$dir")"
    if [ -z "$lowest" ] || [ "$have" -lt "$lowest" ]; then lowest="$have"; fi
  done
  if [ "$lowest" -lt "$MIN_FREE_MB" ]; then
    printf 'Мало места на диске: свободно %s МБ, нужно не меньше %s МБ.\n' "$lowest" "$MIN_FREE_MB" >&2
    printf 'Освободите место (apt-get clean; journalctl --vacuum-size=50M; docker builder prune -f) или увеличьте диск.\n' >&2
    return 1
  fi
  printf 'Диск: свободно %s МБ (нужно %s МБ), ok\n' "$lowest" "$MIN_FREE_MB"
}

check_token() { # проверка доступа к репозиторию через API GitHub; токен не попадает в список процессов
  local code
  if [ -n "${GITHUB_TOKEN:-}" ]; then
    code="$(printf 'header = "Authorization: Bearer %s"\n' "$GITHUB_TOKEN" \
      | curl -sS -o /dev/null -w '%{http_code}' -K - "https://api.github.com/repos/${REPO}" 2>/dev/null || true)"
  else
    code="$(curl -sS -o /dev/null -w '%{http_code}' "https://api.github.com/repos/${REPO}" 2>/dev/null || true)"
  fi
  case "$code" in
    200) if [ -n "${GITHUB_TOKEN:-}" ]; then echo "Токен GitHub: ok (доступ к ${REPO} есть)"; else echo "Токен не задан, но репозиторий открыт: ok"; fi ;;
    401) echo "Токен GitHub неверный или отозван. Создайте новый и выполните: sudo bash scripts/setup-token.sh" >&2; return 1 ;;
    403|404)
      if [ -n "${GITHUB_TOKEN:-}" ]; then echo "У токена нет доступа к ${REPO}: нужен fine-grained токен на этот репозиторий с правом Contents: Read-only." >&2
      else echo "Токен GitHub не задан, репозиторий приватный. Выполните: sudo bash scripts/setup-token.sh" >&2; fi
      return 1 ;;
    *) echo "Не удалось связаться с GitHub (ответ: ${code:-нет}). Проверьте интернет на сервере." >&2; return 1 ;;
  esac
}

env_get() { # значение ключа из существующего .env (пусто, если нет)
  [ -f "$APP_DIR/.env" ] || return 0
  grep -m1 "^$1=" "$APP_DIR/.env" | cut -d= -f2- || true
}

load_deploy_env
if [ "$CHECK_ONLY" -eq 1 ]; then
  rc=0
  check_disk || rc=1
  check_token || rc=1
  [ "$rc" -eq 0 ] && echo "Всё готово к деплою." || echo "Деплой пока запускать не стоит." >&2
  exit "$rc"
fi

# Повторный запуск без параметров: берём прежние настройки из .env, чтобы ничего не сбросить.
if [ -f "$APP_DIR/.env" ]; then
  [ -n "$DOMAIN" ] || DOMAIN="$(env_get DEPLOY_DOMAIN)"
  if [ -z "$DOMAIN" ]; then
    first_host="$(env_get ALLOWED_HOSTS | cut -d, -f1)"
    case "$first_host" in ''|'*'|127.0.0.1|localhost) ;; *) DOMAIN="$first_host" ;; esac
  fi
  [ -n "$EMAIL" ] || EMAIL="$(env_get DEPLOY_EMAIL)"
  [ -n "$TZ_NAME" ] || TZ_NAME="$(env_get TIME_ZONE)"
  [ -n "$PORT" ] || PORT="$(env_get WEB_PORT)"
fi
TZ_NAME="${TZ_NAME:-Europe/Moscow}"
PORT="${PORT:-8000}"

[ "$(id -u)" -eq 0 ] || die "запустите от root: sudo -E bash deploy.sh ..."
[ -r /etc/os-release ] || die "не удалось определить систему"
. /etc/os-release
case "${ID:-}" in
  ubuntu|debian) ;;
  *) die "поддерживаются только Ubuntu и Debian (найдено: ${ID:-неизвестно})" ;;
esac
case "$PORT" in ''|*[!0-9]*) die "порт должен быть числом" ;; esac
if [ -n "$DOMAIN" ] && [ "$USE_CERTBOT" -eq 1 ] && [ "$TOUCH_NGINX" -eq 1 ] && [ -z "$EMAIL" ] \
    && [ ! -d "/etc/letsencrypt/live/$DOMAIN" ]; then
  die "для --domain укажите --email (или добавьте --no-certbot)"
fi

# --- git с токеном: токен передаётся заголовком и нигде не сохраняется ---
git_auth() {
  if [ -n "${GITHUB_TOKEN:-}" ]; then
    local basic
    basic="$(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 -w0)"
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraheader GIT_CONFIG_VALUE_0="Authorization: Basic ${basic}" git "$@"
  else
    git "$@"
  fi
}

set_env() { # set_env КЛЮЧ ЗНАЧЕНИЕ — заменить или добавить строку в .env
  local key="$1" value="$2" file="$APP_DIR/.env"
  if grep -q "^${key}=" "$file"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "$file"
  else
    printf '%s=%s\n' "$key" "$value" >> "$file"
  fi
}

gen_secret() { openssl rand -base64 64 | tr -dc 'A-Za-z0-9' | cut -c1-"${1:-48}"; }

nginx_block() {
  cat <<NGINX
server {
    listen 80;
    server_name ${DOMAIN:-_};

    client_max_body_size 10m;

    location / {
        proxy_pass http://127.0.0.1:${PORT};
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
NGINX
}

# --- 0. место на диске: сборка образа требует запаса, иначе она оборвётся на полпути ---
log "Проверяю место на диске"
check_disk || die "деплой не начат. Чтобы пропустить проверку, задайте MIN_FREE_MB=0 (не рекомендуется)."

# --- 1. пакеты (ставим только то, чего нет) ---
log "Проверяю пакеты"
export DEBIAN_FRONTEND=noninteractive
PKGS=()
for tool in curl git openssl; do command -v "$tool" >/dev/null 2>&1 || PKGS+=("$tool"); done
PKGS+=(ca-certificates)
NGINX_FRESH=0
if [ "$TOUCH_NGINX" -eq 1 ] && ! command -v nginx >/dev/null 2>&1; then PKGS+=(nginx); NGINX_FRESH=1; fi
if [ "$TOUCH_NGINX" -eq 1 ] && [ -n "$DOMAIN" ] && [ "$USE_CERTBOT" -eq 1 ] && ! command -v certbot >/dev/null 2>&1; then
  PKGS+=(certbot python3-certbot-nginx)
fi
if [ "$FIREWALL" -eq 1 ] && ! command -v ufw >/dev/null 2>&1; then PKGS+=(ufw); fi
apt-get update -qq
apt-get install -y -qq "${PKGS[@]}" >/dev/null
if ! command -v docker >/dev/null 2>&1; then
  log "Устанавливаю Docker"
  curl -fsSL https://get.docker.com | sh
fi
docker compose version >/dev/null 2>&1 || die "не найден плагин docker compose. Установите docker-compose-plugin и повторите запуск."
systemctl enable --now docker >/dev/null 2>&1 || true

# порт приложения не должен быть занят чужим процессом
if [ ! -d "$APP_DIR/.git" ] && ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]${PORT}\$"; then
  die "порт ${PORT} уже занят. Выберите другой: --port 8100"
fi

# --- 2. код ---
if [ -d "$APP_DIR/.git" ]; then
  log "Обновляю код из GitHub"
  git_auth -C "$APP_DIR" fetch origin "$BRANCH" \
    || die "не удалось получить код из GitHub. Для приватного репозитория сохраните токен: sudo bash scripts/setup-token.sh (или export GITHUB_TOKEN=...)"
  git -C "$APP_DIR" checkout "$BRANCH"
  git -C "$APP_DIR" reset --hard "origin/$BRANCH"
  FIRST_INSTALL=0
else
  log "Скачиваю код из GitHub"
  [ ! -e "$APP_DIR" ] || die "$APP_DIR уже существует и не является клоном репозитория"
  git_auth clone --branch "$BRANCH" "https://github.com/${REPO}.git" "$APP_DIR"
  FIRST_INSTALL=1
fi
git -C "$APP_DIR" remote set-url origin "https://github.com/${REPO}.git"
chmod +x "$APP_DIR"/scripts/*.sh "$APP_DIR"/deploy/entrypoint.sh

# --- 3. настройки .env (при повторном запуске секреты не меняются) ---
if [ ! -f "$APP_DIR/.env" ]; then
  log "Создаю .env с новыми секретами"
  umask 077
  : > "$APP_DIR/.env"
  set_env SECRET_KEY "$(gen_secret 64)"
  set_env DEBUG 0
  set_env POSTGRES_DB shveya
  set_env POSTGRES_USER shveya
  set_env POSTGRES_PASSWORD "$(gen_secret 32)"
  umask 022
fi
set_env TIME_ZONE "$TZ_NAME"
set_env WEB_PORT "$PORT"
[ -z "$DOMAIN" ] || set_env DEPLOY_DOMAIN "$DOMAIN"
[ -z "$EMAIL" ] || set_env DEPLOY_EMAIL "$EMAIL"
if [ -n "$DOMAIN" ]; then
  # 127.0.0.1 и localhost нужны для проверки запуска изнутри сервера; снаружи приложение доступно только через nginx
  set_env ALLOWED_HOSTS "${DOMAIN},127.0.0.1,localhost"
  set_env CSRF_TRUSTED_ORIGINS "https://${DOMAIN}"
else
  set_env ALLOWED_HOSTS "*"
  set_env CSRF_TRUSTED_ORIGINS ""
  set_env SECURE_COOKIES 0
  echo "Внимание: домен не указан. Работа по http, установка на телефон как приложения недоступна."
fi
chmod 600 "$APP_DIR/.env"

# --- 4. запуск ---
log "Собираю и запускаю контейнеры"
cd "$APP_DIR"
docker compose up -d --build

log "Жду, пока приложение ответит"
ok=0
for _ in $(seq 1 60); do
  code="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:${PORT}/login/" || true)"
  if [ "$code" = "200" ] || [ "$code" = "302" ]; then ok=1; break; fi
  sleep 2
done
[ "$ok" -eq 1 ] || { docker compose logs --tail 30 web >&2; die "приложение не запустилось, смотрите журнал выше (последний ответ: ${code:-нет})"; }

# --- 5. первый администратор ---
if [ -n "$ADMIN_PHONE" ]; then
  pw="${ADMIN_PASSWORD:-}"
  if [ -z "$pw" ] && [ -t 0 ]; then
    read -r -s -p "Пароль администратора: " pw; echo
  fi
  if [ -n "$pw" ]; then
    if docker compose exec -T -e DJANGO_SUPERUSER_PASSWORD="$pw" web \
        python manage.py createsuperuser --noinput --phone "$ADMIN_PHONE" --full_name "$ADMIN_NAME" 2>/dev/null; then
      echo "Администратор создан."
    else
      echo "Администратор с таким телефоном уже есть или не создан. Пароль можно задать в /admin/."
    fi
  else
    echo "Пароль не задан. Создайте администратора: docker compose exec web python manage.py createsuperuser"
  fi
elif [ "$FIRST_INSTALL" -eq 1 ]; then
  echo "Создайте администратора: cd $APP_DIR && docker compose exec web python manage.py createsuperuser"
fi

# --- 6. nginx и HTTPS ---
if [ "$TOUCH_NGINX" -eq 0 ] || { [ -z "$DOMAIN" ] && [ "$NGINX_FRESH" -eq 0 ]; }; then
  log "nginx не настраиваю. Добавьте в вашу конфигурацию:"
  nginx_block
  echo
  echo "Приложение слушает только 127.0.0.1:${PORT}. HTTPS и домен настройте в вашем nginx."
  echo "Cookie помечены как защищённые: сайт должен открываться по https. Если пока по http, выполните:"
  echo "  sed -i 's/^SECURE_COOKIES=.*/SECURE_COOKIES=0/' ${APP_DIR}/.env && docker compose -f ${APP_DIR}/docker-compose.yml up -d"
else
  if [ -d /etc/nginx/sites-enabled ]; then
    CONF=/etc/nginx/sites-available/shveya
  else
    CONF=/etc/nginx/conf.d/shveya.conf
  fi
  if [ -f "$CONF" ] && grep -q ssl_certificate "$CONF"; then
    log "nginx уже настроен с HTTPS, не меняю"
    set_env SECURE_COOKIES 1
    docker compose up -d
  else
    log "Добавляю сайт в nginx (существующие сайты не меняю)"
    nginx_block > "$CONF"
    if [ -d /etc/nginx/sites-enabled ]; then ln -sf "$CONF" /etc/nginx/sites-enabled/shveya; fi
    [ "$NGINX_FRESH" -eq 1 ] && rm -f /etc/nginx/sites-enabled/default
    if ! nginx -t; then
      rm -f "$CONF" /etc/nginx/sites-enabled/shveya
      die "конфигурация nginx не прошла проверку, изменения отменены. Используйте --skip-nginx и добавьте блок вручную."
    fi
    if systemctl is-active --quiet nginx; then
      systemctl reload nginx
    else
      systemctl enable --now nginx || {
        systemctl status nginx --no-pager -l | tail -15 >&2
        ss -ltnp 2>/dev/null | grep -E ':(80|443)\s' >&2 || true
        die "nginx не запустился. Чаще всего порт 80 занят другим сервисом (например, apache2): остановите его и повторите запуск скрипта."
      }
    fi

    if [ -n "$DOMAIN" ] && [ "$USE_CERTBOT" -eq 1 ]; then
      log "Получаю сертификат Let's Encrypt"
      if certbot --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --no-eff-email --redirect --non-interactive; then
        set_env SECURE_COOKIES 1
        docker compose up -d
      else
        set_env SECURE_COOKIES 0
        docker compose up -d
        echo "Сертификат не получен: проверьте DNS домена и запустите скрипт ещё раз. Пока сайт работает по http."
      fi
    fi
  fi
fi

# --- 7. фаервол (только по флагу) и копии базы ---
if [ "$FIREWALL" -eq 1 ]; then
  log "Настраиваю фаервол"
  ufw allow OpenSSH >/dev/null
  ufw allow 'Nginx Full' >/dev/null
  ufw --force enable >/dev/null
fi

log "Включаю ежедневную копию базы (02:30, хранение 30 дней)"
cat > /etc/cron.d/shveya-backup <<CRON
30 2 * * * root cd ${APP_DIR} && ./scripts/backup.sh >> /var/log/shveya-backup.log 2>&1
CRON
chmod 644 /etc/cron.d/shveya-backup

log "Готово"
if [ -n "$DOMAIN" ]; then echo "Сайт: https://${DOMAIN}/"; else echo "Сайт: http://$(hostname -I | awk '{print $1}')/"; fi
echo "Администрирование: /admin/"

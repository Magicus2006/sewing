#!/usr/bin/env bash
# Развёртывание и обновление приложения из GitHub на Ubuntu 22.04/24.04 или Debian 12.
#
# Первая установка (репозиторий приватный, нужен токен GitHub с правом чтения):
#   export GITHUB_TOKEN=...            # fine-grained токен, Contents: Read-only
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
Переменные окружения:
  GITHUB_TOKEN          токен для приватного репозитория (в настройках git не сохраняется)
  ADMIN_PASSWORD        пароль первого администратора (если не задан, спросим в терминале)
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
    -h|--help) usage; exit 0 ;;
    *) echo "Неизвестный параметр: $1" >&2; usage; exit 1 ;;
  esac
done

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

env_get() { # значение ключа из существующего .env (пусто, если нет)
  [ -f "$APP_DIR/.env" ] || return 0
  grep -m1 "^$1=" "$APP_DIR/.env" | cut -d= -f2- || true
}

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
    git -c "http.extraheader=Authorization: Basic ${basic}" "$@"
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
    || die "не удалось получить код из GitHub. Для приватного репозитория задайте токен: export GITHUB_TOKEN=..."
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

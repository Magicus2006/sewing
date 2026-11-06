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
# Обновление: тот же запуск ещё раз (git pull, пересборка, миграции). Скрипт можно запускать повторно.
set -euo pipefail

REPO="Magicus2006/sewing"
BRANCH="main"
APP_DIR="/opt/shveya"
DOMAIN=""
EMAIL=""
TZ_NAME="Europe/Moscow"
ADMIN_PHONE=""
ADMIN_NAME="Администратор"
FIREWALL=1

usage() {
  cat <<USAGE
Параметры:
  --domain ДОМЕН        домен сайта; без него сайт откроется по http по IP-адресу
  --email АДРЕС         почта для сертификата Let's Encrypt (нужна вместе с --domain)
  --timezone ЗОНА       часовой пояс цеха, по умолчанию Europe/Moscow
  --admin-phone ТЕЛЕФОН телефон первого администратора (цифры)
  --admin-name ИМЯ      имя первого администратора
  --branch ВЕТКА        ветка репозитория, по умолчанию main
  --no-firewall         не настраивать ufw (если SSH не на стандартном порту)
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
    --branch) BRANCH="${2:-}"; shift 2 ;;
    --no-firewall) FIREWALL=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Неизвестный параметр: $1" >&2; usage; exit 1 ;;
  esac
done

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "запустите от root: sudo -E bash deploy.sh ..."
[ -r /etc/os-release ] || die "не удалось определить систему"
. /etc/os-release
case "${ID:-}" in
  ubuntu|debian) ;;
  *) die "поддерживаются только Ubuntu и Debian (найдено: ${ID:-неизвестно})" ;;
esac
if [ -n "$DOMAIN" ] && [ -z "$EMAIL" ]; then die "для --domain укажите --email"; fi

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

# --- 1. пакеты ---
log "Устанавливаю пакеты"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl git openssl nginx certbot python3-certbot-nginx ufw >/dev/null
if ! command -v docker >/dev/null 2>&1; then
  log "Устанавливаю Docker"
  curl -fsSL https://get.docker.com | sh
fi
docker compose version >/dev/null 2>&1 || die "не найден плагин docker compose. Установите docker-compose-plugin и повторите запуск."
systemctl enable --now docker >/dev/null 2>&1 || true

# --- 2. код ---
if [ -d "$APP_DIR/.git" ]; then
  log "Обновляю код из GitHub"
  git_auth -C "$APP_DIR" fetch origin "$BRANCH"
  git -C "$APP_DIR" checkout "$BRANCH"
  git -C "$APP_DIR" reset --hard "origin/$BRANCH"
  FIRST_INSTALL=0
else
  log "Скачиваю код из GitHub"
  [ ! -e "$APP_DIR" ] || die "$APP_DIR уже существует и не является клоном репозитория"
  git_auth clone --branch "$BRANCH" "https://github.com/${REPO}.git" "$APP_DIR"
  FIRST_INSTALL=1
fi
# на случай, если в настройках остался адрес с токеном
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
if [ -n "$DOMAIN" ]; then
  set_env ALLOWED_HOSTS "$DOMAIN"
  set_env CSRF_TRUSTED_ORIGINS "https://${DOMAIN}"
else
  set_env ALLOWED_HOSTS "*"
  set_env CSRF_TRUSTED_ORIGINS ""
  set_env SECURE_COOKIES 0
  echo "Внимание: домен не указан. Сайт работает по http, установка на телефон как приложения недоступна."
fi
chmod 600 "$APP_DIR/.env"

# --- 4. запуск ---
log "Собираю и запускаю контейнеры"
cd "$APP_DIR"
docker compose up -d --build

log "Жду, пока приложение ответит"
ok=0
for _ in $(seq 1 60); do
  code="$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/login/ || true)"
  if [ "$code" = "200" ] || [ "$code" = "302" ]; then ok=1; break; fi
  sleep 2
done
[ "$ok" -eq 1 ] || { docker compose logs --tail 50 web >&2; die "приложение не запустилось, смотрите журнал выше"; }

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
    echo "Пароль администратора не задан. Создайте его командой: docker compose exec web python manage.py createsuperuser"
  fi
elif [ "$FIRST_INSTALL" -eq 1 ]; then
  echo "Создайте администратора: cd $APP_DIR && docker compose exec web python manage.py createsuperuser"
fi

# --- 6. nginx и HTTPS ---
log "Настраиваю nginx"
SERVER_NAME="${DOMAIN:-_}"
cat > /etc/nginx/sites-available/shveya <<NGINX
server {
    listen 80;
    server_name ${SERVER_NAME};

    client_max_body_size 10m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
NGINX
ln -sf /etc/nginx/sites-available/shveya /etc/nginx/sites-enabled/shveya
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

if [ -n "$DOMAIN" ]; then
  log "Получаю сертификат Let's Encrypt"
  if certbot --nginx -d "$DOMAIN" -m "$EMAIL" --agree-tos --no-eff-email --redirect --non-interactive; then
    set_env SECURE_COOKIES 1
    docker compose up -d
  else
    set_env SECURE_COOKIES 0
    docker compose up -d
    echo "Сертификат не получен: проверьте, что запись DNS домена указывает на этот сервер, и запустите скрипт ещё раз."
    echo "Пока сайт работает по http."
  fi
fi

# --- 7. фаервол и копии базы ---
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

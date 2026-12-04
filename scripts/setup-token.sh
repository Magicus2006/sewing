#!/usr/bin/env bash
# Сохраняет токен GitHub в защищённый файл, из которого его читает scripts/deploy.sh.
#
#   sudo bash scripts/setup-token.sh              спросит токен (ввод не отображается), проверит его и сохранит
#   sudo bash scripts/setup-token.sh --no-verify  сохранить без проверки через GitHub (например, нет интернета)
#   sudo bash scripts/setup-token.sh --remove     удалить токен из файла (когда токен отозван)
#
# Файл: /etc/shveya/deploy.env, права 600, каталог 700. Другое место: DEPLOY_ENV_FILE=/путь/к/файлу.
# Токен нигде не печатается (в сообщении видны только последние 4 символа), в историю команд не попадает.
# Нужен fine-grained токен только на репозиторий Magicus2006/sewing с правом Contents: Read-only.
set -euo pipefail

REPO="Magicus2006/sewing"
ENV_FILE="${DEPLOY_ENV_FILE:-/etc/shveya/deploy.env}"
VERIFY=1
REMOVE=0

die() { printf 'Ошибка: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --no-verify) VERIFY=0; shift ;;
    --remove) REMOVE=1; shift ;;
    -h|--help) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "неизвестный параметр: $1" ;;
  esac
done

drop_token_line() { # печатает файл без строки GITHUB_TOKEN=
  [ -f "$ENV_FILE" ] || return 0
  grep -v '^GITHUB_TOKEN=' "$ENV_FILE" || true
}

write_file() { # write_file ТЕКСТ — атомарно заменяет файл с правами 600
  local dir tmp
  dir="$(dirname "$ENV_FILE")"
  mkdir -p "$dir"
  chmod 700 "$dir" 2>/dev/null || true
  tmp="$(mktemp "$dir/.deploy.env.XXXXXX")"
  chmod 600 "$tmp"
  printf '%s' "$1" > "$tmp"
  mv -f "$tmp" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
}

if [ "$REMOVE" -eq 1 ]; then
  [ -f "$ENV_FILE" ] || { echo "Файла $ENV_FILE нет, удалять нечего."; exit 0; }
  rest="$(drop_token_line)"
  if [ -n "$rest" ]; then write_file "$rest"$'\n'; else rm -f "$ENV_FILE"; fi
  echo "Токен удалён из $ENV_FILE. Не забудьте отозвать его и на GitHub."
  exit 0
fi

# --- ввод токена ---
if [ -t 0 ]; then
  read -r -s -p "Токен GitHub (ввод не отображается): " TOKEN
  echo
else
  read -r TOKEN || true      # токен можно подать со стандартного ввода: printf '%s\n' "$TOKEN" | sudo bash scripts/setup-token.sh
fi
TOKEN="$(printf '%s' "$TOKEN" | tr -d '[:space:]')"
[ -n "$TOKEN" ] || die "токен пустой"
case "$TOKEN" in
  github_pat_*|ghp_*|gho_*|ghu_*|ghs_*) ;;
  *) die "это не похоже на токен GitHub: он начинается с github_pat_ (fine-grained) или ghp_ (classic)" ;;
esac
case "$TOKEN" in *[!A-Za-z0-9_]*) die "в токене допустимы только латинские буквы, цифры и подчёркивание" ;; esac
LAST4="${TOKEN: -4}"

# --- проверка доступа к репозиторию (токен передаётся через stdin, а не аргументом: в списке процессов его не видно) ---
if [ "$VERIFY" -eq 1 ]; then
  code="$(printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" \
    | curl -sS -o /dev/null -w '%{http_code}' -K - "https://api.github.com/repos/${REPO}" 2>/dev/null || true)"
  case "$code" in
    200) echo "Токен ...$LAST4 принят GitHub, доступ к ${REPO} есть." ;;
    401) die "GitHub не принял токен (неверный или отозван). Файл не изменён." ;;
    403|404) die "у токена нет доступа к ${REPO}. Нужен fine-grained токен именно на этот репозиторий с правом Contents: Read-only. Файл не изменён." ;;
    *) die "не удалось связаться с GitHub (ответ: ${code:-нет}). Проверьте интернет или запустите с --no-verify. Файл не изменён." ;;
  esac
fi

# --- запись: остальные строки файла (например, ADMIN_PASSWORD) сохраняются ---
rest="$(drop_token_line)"
new="GITHUB_TOKEN=${TOKEN}"$'\n'
[ -n "$rest" ] && new="${rest}"$'\n'"${new}"
write_file "$new"

echo "Токен ...$LAST4 сохранён в $ENV_FILE (права 600)."
echo "Проверить токен и место на диске: sudo bash scripts/deploy.sh --check"
echo "Обновить сервер:                  sudo bash scripts/deploy.sh"

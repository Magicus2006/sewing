# Швейный цех: учёт заказов, выработки и зарплаты

Реализован этап 1 и этап 2 из технического задания.

- Этап 1: цеха, бригады, швеи, пользователи и роли, область видимости, вход по паролю с последующей привязкой устройства и входом по PIN, PWA-манифест.
- Этап 2: шаблоны изделий, заказы, изделия в заказе, расчёт расценок (`production/calc.py`), пересчёт через `production/services.py`.

Дальше по ТЗ: этап 3 (журнал выработки), этап 4 (периоды, выплаты), этап 5 (отчёты и импорт).

## Запуск для разработки

    pip install -r requirements.txt
    python manage.py migrate
    python manage.py seed_demo        # демо-данные, телефоны 70000000001–04, пароль demo1234
    DEBUG=1 python manage.py runserver
    python -m pytest

Админка: `/admin/` (только роль «Администратор»). Там заводятся цеха, бригады, швеи, пользователи с паролями, шаблоны и заказы. Отзыв устройства: раздел «Устройства», снять галочку «Действует».

## Установка на сервер одной командой (Ubuntu 22.04 / 24.04 или Debian 12)

Скрипт `scripts/deploy.sh` ставит Docker, nginx, certbot и ufw, скачивает код из GitHub, создаёт `.env` с новыми секретами, запускает приложение, выпускает HTTPS-сертификат, создаёт первого администратора и включает ежедневную копию базы. Его можно запускать повторно: он обновит код и пересоберёт контейнеры, секреты не изменятся.

Репозиторий приватный, поэтому нужен токен GitHub только с правом чтения (fine-grained, Contents: Read-only). В настройках git на сервере токен не сохраняется.

    export GITHUB_TOKEN=...
    curl -fsSL -H "Authorization: Bearer $GITHUB_TOKEN" \
      https://raw.githubusercontent.com/Magicus2006/sewing/main/scripts/deploy.sh -o deploy.sh
    sudo -E bash deploy.sh --domain shveya.example.com --email you@example.com \
      --admin-phone 79001234567 --admin-name "Иван Петров" --timezone Europe/Moscow

Перед запуском направьте запись DNS домена на IP сервера. Без `--domain` сайт откроется по http по IP-адресу, но установка на телефон как приложения требует HTTPS. Пароль администратора скрипт спросит в терминале или возьмёт из переменной `ADMIN_PASSWORD`. Если SSH на нестандартном порту, добавьте `--no-firewall`. Все параметры: `bash deploy.sh --help`.

## Обновление

Запустите ту же команду `deploy.sh` ещё раз (нужен `GITHUB_TOKEN`). Параметры домена и почты повторять обязательно.

Копии базы лежат в `/var/backups/shveya`. Восстановление:

    gunzip -c /var/backups/shveya/db-ГГГГ-ММ-ДД.sql.gz | docker compose exec -T db psql -U shveya shveya

#!/usr/bin/env bash
# BookStack без Docker на сервері з Galène (Ubuntu 24.04/26.04): nginx + PHP-FPM + MariaDB.
#
#   sudo ./install-bookstack.sh
#
# Повторний запуск = оновлення: спершу резервна копія, потім нова версія; паролі, групи й уроки зберігаються.
#
# Змінні (необов'язково):
#   DOMAIN          адреса BookStack (lessons.artgruden.duckdns.org)
#   ADMIN_EMAIL     логін адміністратора (admin@<DOMAIN>)
#   SITE_NAME       назва сайту (Уроки)
#   ACME_EMAIL      пошта для Let's Encrypt (порожньо = без пошти)
#   BOOKSTACK_REPO  джерело коду; BOOKSTACK_REF — гілка або тег (release)
#   RECORDINGS_DATA_DIR  дані recordings-web (/var/lib/galene-recordings)
set -euo pipefail

log()  { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m  %s\n' "$*" >&2; }
die()  { printf '\033[1;31mПомилка:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "запускайте через sudo/root"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd /   # користувач bookstack не має доступу до теки, з якої запущено скрипт

APP_DIR=/opt/bookstack
TOOLS_DIR=/opt/bookstack-lessons
CONF_DIR=/etc/bookstack-lessons
STATE_DIR=/var/lib/bookstack-lessons
ENV_FILE="$CONF_DIR/lessons.env"
# Ім'я після «galene» за абеткою: сервером за замовчуванням для порту 443 лишається Galène
NGX_SITE=/etc/nginx/sites-available/lessons-bookstack
NGX_LINK=/etc/nginx/sites-enabled/lessons-bookstack

old() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -1 || true; }
OLD_URL="$(old BASE_URL)"
DOMAIN="${DOMAIN:-${OLD_URL#https://}}"; DOMAIN="${DOMAIN:-lessons.artgruden.duckdns.org}"
ADMIN_EMAIL="${ADMIN_EMAIL:-admin@$DOMAIN}"
SITE_NAME="${SITE_NAME:-Уроки}"
ACME_EMAIL="${ACME_EMAIL:-}"
BOOKSTACK_REPO="${BOOKSTACK_REPO:-https://source.bookstackapp.com/bookstack.git}"
BOOKSTACK_REF="${BOOKSTACK_REF:-release}"
RECORDINGS_DATA_DIR="${RECORDINGS_DATA_DIR:-$(old RECORDINGS_DATA_DIR)}"; RECORDINGS_DATA_DIR="${RECORDINGS_DATA_DIR:-/var/lib/galene-recordings}"
DISPLAY_TZ="${DISPLAY_TZ:-$(old DISPLAY_TZ)}"; DISPLAY_TZ="${DISPLAY_TZ:-Europe/Berlin}"
AAC_BITRATE="${AAC_BITRATE:-$(old AAC_BITRATE)}"; AAC_BITRATE="${AAC_BITRATE:-96k}"
case "$DOMAIN" in *[!A-Za-z0-9.-]*|'') die "DOMAIN: лише ім'я хоста, без https:// і шляху";; esac
if [ -n "$OLD_URL" ] && [ "$OLD_URL" != "https://$DOMAIN" ]; then
  die "BookStack уже встановлено на $OLD_URL. Зміна адреси описана в README («Зміна адреси»)."
fi

for f in groups.conf backup-bookstack.sh theme/functions.php lessons/lessons.py lessons/helper.php; do
  [ -f "$HERE/$f" ] || die "не знайдено $HERE/$f: запускайте з теки репозиторію"
done
[ "$(df -Pm /opt | awk 'NR==2{print $4}')" -ge 2000 ] || die "потрібно щонайменше 2 ГБ вільного місця в /opt"
[ "$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo)" -ge 700 ] || warn "вільної пам'яті менше 700 МБ: стежте за дзвінками Galène"
if [ ! -d "$RECORDINGS_DATA_DIR" ]; then
  warn "немає $RECORDINGS_DATA_DIR (recordings-web): BookStack працюватиме, але публікувати буде нічого"
fi

# --- 1. Пакети --------------------------------------------------------------
log "Встановлюю пакети"
export DEBIAN_FRONTEND=noninteractive
APT=(apt-get -o DPkg::Lock::Timeout=600)
"${APT[@]}" update -qq
PKGS=(nginx certbot python3-certbot-nginx git unzip ffmpeg openssl composer
      php-cli php-fpm php-mysql php-xml php-mbstring php-curl php-gd php-zip)
# Якщо на сервері вже є MySQL або MariaDB, беремо її, а не ставимо другу
if ! command -v mariadbd >/dev/null && ! command -v mysqld >/dev/null; then PKGS+=(mariadb-server); fi
"${APT[@]}" install -y -qq --no-install-recommends "${PKGS[@]}" >/dev/null

PHP_VER="$(find /etc/php -mindepth 2 -maxdepth 2 -name fpm -printf '%h\n' | xargs -rn1 basename | sort -V | tail -1)"
[ -n "$PHP_VER" ] && [ "$(printf '8.3\n%s\n' "$PHP_VER" | sort -V | head -1)" = 8.3 ] \
  || die "BookStack потребує PHP 8.3 або новішого, знайдено '${PHP_VER:-нічого}'"
PHP="/usr/bin/php$PHP_VER"; FPM="php$PHP_VER-fpm"
SQL="$(command -v mariadb || command -v mysql)"

id bookstack >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin bookstack
as_bs() { runuser -u bookstack -- env HOME="$STATE_DIR/composer" COMPOSER_NO_INTERACTION=1 "$@"; }
artisan() { (cd "$APP_DIR" && as_bs "$PHP" artisan "$@"); }
install -d -m 0700 "$CONF_DIR" "$STATE_DIR"
chmod 0711 "$STATE_DIR"
install -d -m 0700 -o bookstack -g bookstack "$STATE_DIR/composer"

# --- 2. Утиліти -------------------------------------------------------------
install -d -m 0755 "$TOOLS_DIR"
install -m 0644 "$HERE/lessons/lessons.py" "$HERE/lessons/helper.php" "$TOOLS_DIR/"
install -m 0755 "$HERE/backup-bookstack.sh" "$TOOLS_DIR/backup-bookstack.sh"
printf '#!/bin/sh\nexec python3 -I %s/lessons.py "$@"\n' "$TOOLS_DIR" > /usr/local/bin/lessons
chmod 0755 /usr/local/bin/lessons
[ -f "$CONF_DIR/groups.conf" ] || install -m 0600 "$HERE/groups.conf" "$CONF_DIR/groups.conf"

# --- 3. База даних ----------------------------------------------------------
systemctl enable --now mariadb >/dev/null 2>&1 || systemctl enable --now mysql >/dev/null 2>&1 || true
"$SQL" -e 'SELECT 1' >/dev/null || die "немає доступу root до бази даних через сокет"
FIRST=0
if [ ! -f "$APP_DIR/.env" ]; then
  FIRST=1
  log "Створюю базу bookstack"
  DB_PASS="$(openssl rand -hex 24)"
  "$SQL" <<SQL_EOF
CREATE DATABASE IF NOT EXISTS bookstack CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'bookstack'@'localhost' IDENTIFIED BY '$DB_PASS';
ALTER USER 'bookstack'@'localhost' IDENTIFIED BY '$DB_PASS';
GRANT ALL PRIVILEGES ON bookstack.* TO 'bookstack'@'localhost';
SQL_EOF
elif [ -f "$STATE_DIR/installed" ]; then
  log "Резервна копія перед оновленням"
  "$TOOLS_DIR/backup-bookstack.sh"
fi

# --- 4. Код BookStack -------------------------------------------------------
if [ ! -d "$APP_DIR/.git" ]; then
  log "Завантажую BookStack ($BOOKSTACK_REF)"
  install -d -m 0755 -o bookstack -g bookstack "$APP_DIR"
  as_bs git clone -q --depth 1 --branch "$BOOKSTACK_REF" "$BOOKSTACK_REPO" "$APP_DIR"
else
  log "Оновлюю BookStack ($BOOKSTACK_REF)"
  as_bs git -C "$APP_DIR" fetch -q --depth 1 "$BOOKSTACK_REPO" "$BOOKSTACK_REF"
  if [ -f "$STATE_DIR/installed" ]; then
    trap 'warn "оновлення перервано, сайт у режимі обслуговування. Виправте причину й запустіть скрипт ще раз (або: cd $APP_DIR && sudo -u bookstack php artisan up)"' EXIT
    artisan down --retry=30 >/dev/null
  fi
  as_bs git -C "$APP_DIR" reset -q --hard FETCH_HEAD
fi
log "Залежності PHP (composer)"
as_bs "$PHP" "$(command -v composer)" install --working-dir="$APP_DIR" --no-dev --prefer-dist -q

install -d -m 0755 -o bookstack -g bookstack "$APP_DIR/themes/lessons"
install -m 0644 "$HERE/theme/functions.php" "$APP_DIR/themes/lessons/functions.php"

set_env() {  # ключ значення: замінює рядок у .env або дописує
  if grep -q "^$1=" "$APP_DIR/.env"; then sed -i "s|^$1=.*|$1=$2|" "$APP_DIR/.env"
  else printf '%s=%s\n' "$1" "$2" >> "$APP_DIR/.env"; fi
}
if [ "$FIRST" = 1 ]; then
  install -m 0640 -o bookstack -g bookstack "$APP_DIR/.env.example" "$APP_DIR/.env"
  set_env APP_URL "https://$DOMAIN"
  set_env DB_HOST localhost; set_env DB_DATABASE bookstack
  set_env DB_USERNAME bookstack; set_env DB_PASSWORD "$DB_PASS"
  set_env APP_LANG uk
  set_env APP_DISPLAY_TIMEZONE "$DISPLAY_TZ"
  set_env APP_THEME lessons
  set_env STORAGE_TYPE local_secure_restricted   # картинки конспекту теж видно лише тим, хто бачить сторінку
  set_env FILE_UPLOAD_SIZE_LIMIT 500
  set_env SESSION_SECURE_COOKIE true
  set_env SESSION_LIFETIME 1440
  set_env MAIL_DRIVER log                        # пошти немає; SMTP описано в README
  artisan key:generate --force >/dev/null
fi
chown -R bookstack:bookstack "$APP_DIR/storage" "$APP_DIR/bootstrap/cache" "$APP_DIR/public/uploads"
chmod 0750 "$APP_DIR/storage"

log "Міграції бази"
artisan migrate --force >/dev/null
artisan cache:clear >/dev/null; artisan view:clear >/dev/null

# Пароль лежить у файлі, доки його не показано: якщо далі впаде, наприклад, certbot, повторний запуск його не загубить
ADMIN_PW_FILE="$STATE_DIR/admin-password"
if [ ! -f "$STATE_DIR/installed" ] && [ ! -f "$ADMIN_PW_FILE" ]; then
  # Стандартний admin@admin.com / password замінюємо до того, як сайт стане доступним
  ADMIN_PW="$(openssl rand -hex 10)"
  artisan bookstack:create-admin --initial --name="Адміністратор" --email="$ADMIN_EMAIL" --password="$ADMIN_PW" >/dev/null \
    || die "не вдалося задати пароль адміністратора"
  (umask 077; printf '%s\n' "$ADMIN_PW" > "$ADMIN_PW_FILE")
  as_bs "$PHP" "$TOOLS_DIR/helper.php" "$APP_DIR" settings "$SITE_NAME"
fi

# --- 5. PHP-FPM -------------------------------------------------------------
log "PHP-FPM: окремий пул bookstack"
cat > "/etc/php/$PHP_VER/fpm/pool.d/bookstack.conf" <<EOF
; створено install-bookstack.sh
[bookstack]
user = bookstack
group = bookstack
listen = /run/php/bookstack.sock
listen.owner = www-data
listen.group = www-data
; процеси з'являються лише на час запитів: без відвідувачів пам'ять вільна для Galène
pm = ondemand
pm.max_children = 8
pm.process_idle_timeout = 30s
pm.max_requests = 300
request_terminate_timeout = 900
php_admin_value[memory_limit] = 256M
php_admin_value[upload_max_filesize] = 500M
php_admin_value[post_max_size] = 510M
php_admin_value[max_execution_time] = 900
php_admin_flag[expose_php] = off
EOF
# Коли процесора бракує, Galène має перевагу (вага за замовчуванням 100)
for unit in "$FPM" mariadb; do
  install -d "/etc/systemd/system/$unit.service.d"
  printf '# створено install-bookstack.sh\n[Service]\nCPUWeight=30\n' > "/etc/systemd/system/$unit.service.d/lessons-priority.conf"
done
systemctl daemon-reload
systemctl enable "$FPM" >/dev/null 2>&1 || true
"php-fpm$PHP_VER" -t 2>/dev/null || die "помилка в конфігурації PHP-FPM: php-fpm$PHP_VER -t"
systemctl restart "$FPM"

# --- 6. nginx і сертифікат --------------------------------------------------
log "nginx: https://$DOMAIN"
CERT="/etc/letsencrypt/live/$DOMAIN"
if [ ! -f "$CERT/fullchain.pem" ]; then
  DNS_IP="$(getent ahostsv4 "$DOMAIN" | awk '{print $1; exit}' || true)"
  [ -n "$DNS_IP" ] || die "$DOMAIN не має A-запису. Для DuckDNS піддомен успадковує IP головного імені: перевірте його в кабінеті."
  cat > "$NGX_SITE" <<EOF
server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    return 404;
}
EOF
  ln -sf "$NGX_SITE" "$NGX_LINK"
  nginx -t 2>/dev/null || { rm -f "$NGX_LINK"; nginx -t || true; die "nginx -t не пройшов (новий сайт вимкнено, Galène не зачеплено)"; }
  systemctl reload nginx
  MAIL=(--register-unsafely-without-email); [ -z "$ACME_EMAIL" ] || MAIL=(-m "$ACME_EMAIL")
  certbot certonly --nginx -d "$DOMAIN" --non-interactive --agree-tos "${MAIL[@]}" \
      --keep-until-expiring --deploy-hook "systemctl reload nginx" \
    || die "certbot не отримав сертифікат: $DOMAIN вказує на $DNS_IP; перевірте, що це цей сервер і порт 80 відкритий"
fi

[ ! -f "$NGX_SITE" ] || cp -a "$NGX_SITE" "$STATE_DIR/nginx-site.bak"
cat > "$NGX_SITE" <<EOF
# створено install-bookstack.sh
# Посилання груп (/g/<ключ>) дають доступ, тому не потрапляють у журнал
map "\$request_uri \$http_referer" \$lessons_log { "~(^| https?://[^/]+)/g/" 0; default 1; }

server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;
    access_log /var/log/nginx/access.log combined if=\$lessons_log;
    return 301 https://\$host\$request_uri;
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    server_name $DOMAIN;

    ssl_certificate     $CERT/fullchain.pem;
    ssl_certificate_key $CERT/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:lessons_ssl:5m;
    ssl_session_timeout 1d;

    access_log /var/log/nginx/access.log combined if=\$lessons_log;

    root $APP_DIR/public;
    index index.php;
    client_max_body_size 510m;
    client_body_timeout 300s;

    location / { try_files \$uri \$uri/ /index.php?\$query_string; }

    # Скидання пароля поштою вимкнено, бо SMTP немає. Після налаштування SMTP приберіть цей рядок.
    location ^~ /password/ { return 302 /login; }

    location = /index.php {
        include fastcgi_params;
        fastcgi_param SCRIPT_FILENAME \$document_root/index.php;
        fastcgi_param HTTP_PROXY "";
        fastcgi_pass unix:/run/php/bookstack.sock;
        fastcgi_read_timeout 900s;
    }
    location ~ \.php\$ { return 404; }
    location ~ /\.   { return 404; }
}
EOF
ln -sf "$NGX_SITE" "$NGX_LINK"
if ! nginx -t 2>/dev/null; then
  nginx -t || true
  if [ -f "$STATE_DIR/nginx-site.bak" ]; then cp -a "$STATE_DIR/nginx-site.bak" "$NGX_SITE"; else rm -f "$NGX_LINK"; fi
  die "nginx -t не пройшов; попередній конфіг повернуто, Galène не зачеплено"
fi
systemctl reload nginx

# --- 7. Конфіг утиліт, резервні копії ---------------------------------------
if [ ! -f "$ENV_FILE" ]; then
  (umask 077; cat > "$ENV_FILE" <<EOF
BASE_URL=https://$DOMAIN
BOOKSTACK_DIR=$APP_DIR
RECORDINGS_DATA_DIR=$RECORDINGS_DATA_DIR
DISPLAY_TZ=$DISPLAY_TZ
AAC_BITRATE=$AAC_BITRATE
EOF
  )
fi
sed -i '/^PHP=/d' "$ENV_FILE"; echo "PHP=$PHP" >> "$ENV_FILE"

cat > /etc/systemd/system/bookstack-backup.service <<EOF
[Unit]
Description=BookStack: резервна копія бази й налаштувань
[Service]
Type=oneshot
Nice=19
IOSchedulingClass=idle
ExecStart=$TOOLS_DIR/backup-bookstack.sh
EOF
cat > /etc/systemd/system/bookstack-backup.timer <<EOF
[Unit]
Description=BookStack: щоденна резервна копія
[Timer]
OnCalendar=*-*-* 04:40
Persistent=true
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now bookstack-backup.timer >/dev/null

# --- 8. Перевірка й групи ---------------------------------------------------
[ "$FIRST" = 1 ] || artisan up >/dev/null
trap - EXIT
code=000
for _ in $(seq 1 15); do
  code="$(curl -s -o /dev/null -m 10 -w '%{http_code}' --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/login" || true)"
  [ "$code" = 200 ] && break; sleep 1
done
[ "$code" = 200 ] || die "https://$DOMAIN/login відповідає $code. Журнали: $APP_DIR/storage/logs/laravel.log, /var/log/nginx/error.log"

if [ -f "$ADMIN_PW_FILE" ]; then
  echo; log "Адміністратор (пароль показано один раз)"
  echo "   Логін:   $ADMIN_EMAIL"
  echo "   Пароль:  $(cat "$ADMIN_PW_FILE")"; echo
  rm -f "$ADMIN_PW_FILE"
fi
touch "$STATE_DIR/installed"
log "Групи з $CONF_DIR/groups.conf"
lessons setup

echo; log "Готово: https://$DOMAIN  (BookStack $(cat "$APP_DIR/version"))"
cat <<EOF
   Опублікувати запис:   sudo lessons
   Посилання груп:       sudo lessons link
   Додати ведучого:      sudo lessons leader add <кімната> <email> <Ім'я>
   Змінити групи:        $CONF_DIR/groups.conf, потім sudo lessons setup
EOF

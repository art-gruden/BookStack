# BookStack для груп Galène

Записи уроків і конспекти на `https://lessons.artgruden.duckdns.org`: одна книга на групу, розділи за місяцями, сторінка на урок (плеєр, конспект, матеріали). Працює поруч із Galène без Docker: nginx, PHP-FPM, MariaDB.

## Рішення

| Питання | Вибір |
|---|---|
| Вхід учнів | посилання з ключем (або спільний логін) на групу; видно лише книгу своєї групи |
| Конспекти | пишуть адміністратор і ведучі (особисті логіни), учні читають |
| Публікація | вручну, командою `sudo lessons` |
| Аудіо | лише спільний запис дзвінка, M4A 96 кбіт/с (≈ 43 МБ на годину) |
| Копії в `/recordings/` | нічого не видаляється |

## Встановлення й оновлення

Потрібні Ubuntu 24.04 або 26.04, встановлений Galène з nginx, відкритий порт 80 і ≥ 2 ГБ вільного місця.

```bash
sudo git clone https://github.com/art-gruden/BookStack.git /home/BookStack
cd /home/BookStack
nano groups.conf              # перевірте назви кімнат ДО першого запуску
sudo ./install-bookstack.sh
```

Скрипт показує посилання груп, а також (один раз) пароль адміністратора й паролі груп: збережіть їх.

**Оновлення:** `cd /home/BookStack && sudo git pull && sudo ./install-bookstack.sh`. Спершу робиться резервна копія; паролі, групи та уроки зберігаються. Оновлюйте регулярно: у BookStack виходять виправлення безпеки.

Якщо встановлення перервалося (наприклад, certbot), виправте причину й запустіть ще раз.

## Щоденна робота

```bash
sudo lessons                            # список нових записів → номер → тема → опубліковано
sudo lessons list --all                 # усі записи з посиланнями на уроки
sudo lessons publish 3 -t "Тема"        # те саме без запитань
sudo lessons publish 3 -r yednist-serdets   # запис з іншої кімнати в цю групу
sudo lessons groups                     # стан груп і кімнати, яких немає в налаштуваннях
```

Запис з'являється у списку, коли `recordings-web` закінчив обробку (приблизно 5 хв після дзвінка). Після публікації урок одразу видно групі. Конспект ведучий пише в браузері: «Редагувати» на сторінці уроку.

## Вхід учнів за посиланням

```bash
sudo lessons link                          # посилання всіх груп
sudo lessons link yednist-serdets          # однієї групи
sudo lessons link yednist-serdets --new    # замінити: старе посилання й пароль не діють, усі виходять
```

Учень відкриває `https://lessons.artgruden.duckdns.org/g/<ключ>` і одразу бачить книгу своєї групи. Пристрій пам'ятає вхід рік, тож далі досить звичайної адреси сайту.

- **Посилання = доступ.** Хто його має, той читає уроки групи. Надсилайте його лише в чат групи.
- **Хтось пішов із групи:** `sudo lessons link <кімната> --new` і нове посилання решті.
- Вихід на одному пристрої не зачіпає інших.
- Ведучого й адміністратора посилання не перемикає на спільний логін: їхній вхід лишається.
- У вбудованому браузері Telegram чи Viber вхід пам'ятається окремо від Safari або Chrome.
- Ключі лежать у `/var/lib/bookstack-lessons/state.json` (лише root); у базі тільки їхні SHA-256, у журнал nginx вони не пишуться.

## Групи, паролі, ведучі

```bash
sudo nano /etc/bookstack-lessons/groups.conf && sudo lessons setup   # додати або перейменувати групу
sudo lessons password yednist-serdets                                # новий пароль групи; посилання не змінюється
sudo lessons leader add yednist-serdets olena@example.com Олена К.   # ведучий; пароль показується один раз
sudo lessons leader remove yednist-serdets olena@example.com
```

- Ліворуч у `groups.conf` стоїть **назва кімнати Galène** (з посилання `/group/<кімната>/`), праворуч — назва групи.
- Після першого встановлення діє файл у `/etc/bookstack-lessons/`, а не той, що в репозиторії.
- Прибрана з файла група нічого не видаляє: книгу й логін видаляють у BookStack вручну.
- Зі спільного логіна не можна змінити пароль чи пошту, увімкнути MFA або видалити обліковий запис (`theme/functions.php`).

## Сусідство з Galène

- Окремий сайт nginx `lessons-bookstack`; конфіг Galène не змінюється, а помилковий новий конфіг не вмикається.
- PHP-процеси запускаються лише на час запитів. PHP-FPM і MariaDB мають `CPUWeight=30` проти 100 у Galène, конвертація йде одним потоком із `nice 19`.
- `lessons` тільки читає `/var/lib/galene-recordings`.

## Резервні копії

Щодня о 04:40 база, `.env` і налаштування груп зберігаються в `/var/backups/bookstack` (останні 14). **Аудіо й картинки туди не входять**, і все це лежить на тому самому диску. Копію на інший комп'ютер робіть звідти:

```bash
rsync -a --rsync-path="sudo rsync" <user>@81.27.102.147:/var/backups/bookstack/ ./bookstack-backup/db/
rsync -a --rsync-path="sudo rsync" <user>@81.27.102.147:/opt/bookstack/storage/uploads/ ./bookstack-backup/uploads/
```

Відновлення бази:

```bash
mkdir /root/restore && tar -C /root/restore -xzf /var/backups/bookstack/bookstack-<дата>.tar.gz
mariadb -e "DROP DATABASE bookstack; CREATE DATABASE bookstack CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
mariadb bookstack < /root/restore/bookstack.sql
cp /root/restore/state.json /var/lib/bookstack-lessons/
```

На новому сервері: запустіть `install-bookstack.sh`, відновіть базу, поверніть `storage/uploads` (власник `bookstack`) і перенесіть `APP_KEY` зі старого `.env`. Потім видаліть рядок `API_TOKEN` з `/etc/bookstack-lessons/lessons.env` і виконайте `lessons setup`.

## Інше

**Зміна адреси:**

```bash
OLD=https://lessons.artgruden.duckdns.org; NEW=https://нова.адреса
cd /opt/bookstack && sudo -u bookstack php artisan bookstack:update-url $OLD $NEW
sudo sed -i "s|^APP_URL=.*|APP_URL=$NEW|" /opt/bookstack/.env
sudo sed -i "s|^BASE_URL=.*|BASE_URL=$NEW|" /etc/bookstack-lessons/lessons.env
cd /home/BookStack && sudo ./install-bookstack.sh
```

Логіни груп лишаються зі старим доменом: це лише імена, пошти за ними немає.

**Пошта:** SMTP не налаштовано, тому скидання пароля листом вимкнено. Щоб увімкнути, задайте `MAIL_*` в `/opt/bookstack/.env`; рядок `location ^~ /password/` треба прибрати і з `install-bookstack.sh`, бо він перезаписує конфіг nginx.

**Журнали:** `/opt/bookstack/storage/logs/laravel.log`, `/var/log/nginx/error.log`, `journalctl -u bookstack-backup`.

## Файли

| Файл | Призначення |
|---|---|
| `install-bookstack.sh` | встановлення й оновлення |
| `groups.conf` | початковий список груп |
| `lessons/lessons.py` | команда `lessons` |
| `lessons/helper.php` | токени й початкові налаштування, яких немає в API |
| `theme/functions.php` | вхід за посиланням, захист спільних логінів |
| `backup-bookstack.sh` | щоденна копія |

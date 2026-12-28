#!/usr/bin/env python3
"""lessons: групи Galène у BookStack і ручна публікація записів уроків.

  sudo lessons                       вибрати запис зі списку й опублікувати
  sudo lessons list [--all]          неопубліковані (або всі) записи
  sudo lessons publish <№|id> [-t «Тема»] [-r кімната] [--force]
  sudo lessons groups                групи, книги, кількість записів
  sudo lessons setup                 створити/оновити групи з groups.conf
  sudo lessons link [кімната]        посилання для входу групи (без кімнати — усі)
  sudo lessons link <кімната> --new  нове посилання й пароль; старі перестають діяти, усі виходять
  sudo lessons password <кімната>    новий пароль спільного логіна групи (посилання не змінюється)
  sudo lessons leader add <кімната> <email> <Ім'я>
  sudo lessons leader remove <кімната> <email>
"""
from __future__ import annotations

import argparse
import hashlib
import html
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

CONF_DIR = Path(os.environ.get("LESSONS_CONF_DIR", "/etc/bookstack-lessons"))
ENV_FILE = CONF_DIR / "lessons.env"
GROUPS_FILE = CONF_DIR / "groups.conf"
STATE_FILE = Path("/var/lib/bookstack-lessons/state.json")
HELPER = Path(__file__).resolve().parent / "helper.php"
MONTHS = ("Січень Лютий Березень Квітень Травень Червень Липень Серпень Вересень Жовтень Листопад Грудень").split()
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # без схожих символів: пароль диктують і набирають з телефона


def die(msg: str) -> None:
    sys.exit(f"Помилка: {msg}")


# --- конфіг і стан ----------------------------------------------------------
def load_env() -> dict[str, str]:
    env = {}
    try:
        text = ENV_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        die(f"немає {ENV_FILE}: спочатку запустіть install-bookstack.sh")
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def save_env(changes: dict[str, str]) -> None:
    lines = [l for l in ENV_FILE.read_text(encoding="utf-8").splitlines() if l.split("=", 1)[0] not in changes]
    write_private(ENV_FILE, "\n".join(lines + [f"{k}={v}" for k, v in changes.items()]) + "\n")


def write_private(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def load_groups() -> dict[str, str]:
    groups: dict[str, str] = {}
    for n, line in enumerate(GROUPS_FILE.read_text(encoding="utf-8").splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        room, sep, name = (x.strip() for x in line.partition("="))
        if not sep or not room or not name:
            die(f"{GROUPS_FILE}, рядок {n}: очікується «кімната = Назва групи»")
        if room in groups or name in groups.values():
            die(f"{GROUPS_FILE}, рядок {n}: кімната або назва повторюється")
        groups[room] = name
    if len({slug(r) for r in groups}) != len(groups):
        die("дві кімнати дають однаковий логін: перейменуйте одну з них")
    return groups


def slug(room: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", room.lower()).strip("-") or die(f"назва кімнати «{room}» без латиниці")


def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {}
    return {"books": {}, "published": {}, "links": {}, **state}


def save_state(state: dict) -> None:
    write_private(STATE_FILE, json.dumps(state, ensure_ascii=False, indent=1))


# --- API BookStack ----------------------------------------------------------
class ApiError(Exception):
    def __init__(self, status: int, text: str):
        try:
            err = json.loads(text)["error"]
            text = " ".join([err["message"], *(m for ms in err.get("validation", {}).values() for m in ms)])
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        super().__init__(f"BookStack відповів {status}: {text[:400]}")
        self.status = status


class LocalHTTPS(http.client.HTTPSConnection):
    """Йде на nginx цього ж сервера, але перевіряє сертифікат справжнього домену (не залежить від DNS і NAT)."""

    def connect(self) -> None:
        sock = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class Api:
    def __init__(self, base_url: str, token: str):
        self.host = urlsplit(base_url).hostname
        self.token = token
        self.ctx = ssl.create_default_context()

    def _send(self, method: str, path: str, body, headers: dict) -> dict:
        conn = LocalHTTPS(self.host, 443, timeout=900, context=self.ctx)
        try:
            conn.request(method, "/api/" + path, body=body, headers={
                "Authorization": f"Token {self.token}", "Accept": "application/json", **headers})
            resp = conn.getresponse()
            text = resp.read().decode("utf-8", "replace")
        except OSError as exc:
            die(f"BookStack недоступний (https://{self.host}): {exc}")
        finally:
            conn.close()
        if resp.status >= 300:
            raise ApiError(resp.status, text)
        return json.loads(text) if text else {}

    def call(self, method: str, path: str, data: dict | None = None) -> dict:
        body = None if data is None else json.dumps(data).encode()
        return self._send(method, path, body, {"Content-Type": "application/json"} if body else {})

    def all(self, path: str, **query) -> list[dict]:
        items: list[dict] = []
        while True:
            page = self.call("GET", f"{path}?" + urlencode({**query, "count": 100, "offset": len(items)}))
            items += page["data"]
            if not page["data"] or len(items) >= page["total"]:
                return items

    def upload(self, page_id: int, name: str, path: Path) -> dict:
        """multipart без завантаження файла в пам'ять."""
        b = "lessons" + secrets.token_hex(16)
        head = "".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                       for k, v in (("name", name), ("uploaded_to", page_id)))
        head += (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
                 "Content-Type: audio/mp4\r\n\r\n")
        tail = f"\r\n--{b}--\r\n".encode()
        headb = head.encode()

        def chunks():
            yield headb
            with path.open("rb") as f:
                while part := f.read(1 << 20):
                    yield part
            yield tail

        size = len(headb) + path.stat().st_size + len(tail)
        return self._send("POST", "attachments", chunks(),
                          {"Content-Type": f"multipart/form-data; boundary={b}", "Content-Length": str(size)})


def helper(env: dict, *args: str) -> str:
    cmd = ["runuser", "-u", "bookstack", "--", env.get("PHP", "php"), str(HELPER), env["BOOKSTACK_DIR"], *args]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd="/")
    if r.returncode:
        die(f"helper.php {args[0]}: {(r.stderr or r.stdout).strip()[-600:]}")
    return r.stdout.strip()


class AdminApi:
    """Тимчасовий токен адміністратора: створюється на час команди й одразу відкликається."""

    def __init__(self, env: dict):
        self.env = env

    def __enter__(self) -> Api:
        self.token = helper(self.env, "token", "admin", "lessons (тимчасовий)", "1")
        return Api(self.env["BASE_URL"], self.token)

    def __exit__(self, *exc) -> None:
        helper(self.env, "revoke", self.token.split(":")[0])


def service_api(env: dict) -> Api:
    if not env.get("API_TOKEN"):
        die("групи ще не створено: sudo lessons setup")
    return Api(env["BASE_URL"], env["API_TOKEN"])


# --- групи ------------------------------------------------------------------
LEADER_PERMS = ["attachment-create-all", "attachment-update-own", "attachment-delete-own", "image-create-all",
                "image-update-own", "image-delete-own", "comment-create-all", "comment-delete-own",
                "content-export", "revision-view-all"]
SERVICE_PERMS = ["access-api", "attachment-create-all"]


def new_password() -> str:
    return "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(4))


def shared_user(users: list[dict], room: str) -> dict | None:
    return next((u for u in users if u.get("external_auth_id") == f"shared:{room}"), None)


def new_link(env: dict, state: dict, room: str, user_id: int) -> None:
    """Ключ знає лише цей сервер (state.json, 0600); BookStack отримує його SHA-256."""
    key = slug(room) + "-" + "".join(secrets.choice(ALPHABET) for _ in range(28))
    helper(env, "link", str(user_id), hashlib.sha256(key.encode()).hexdigest())
    state["links"][room] = key
    save_state(state)


def link_url(env: dict, state: dict, room: str) -> str:
    return f"{env['BASE_URL']}/g/{state['links'][room]}"


def grant(role_id: int, *actions: str) -> dict:
    return {"role_id": role_id, **{a: a in actions for a in ("view", "create", "update", "delete")}}


def find_role(roles: list[dict], ext_id: str) -> dict | None:
    return next((r for r in roles if r.get("external_auth_id") == ext_id), None)


def ensure_role(api: Api, roles: list[dict], ext_id: str, name: str, perms: list[str]) -> int:
    role = find_role(roles, ext_id)
    if role is None:
        role = api.call("POST", "roles", {"display_name": name, "external_auth_id": ext_id, "permissions": perms})
        print(f"  + роль «{name}»")
    elif role["display_name"] != name:
        api.call("PUT", f"roles/{role['id']}", {"display_name": name})
    return role["id"]


def ensure_book(api: Api, state: dict, room: str, name: str) -> int:
    books = {b["id"]: b["name"] for b in api.all("books")}
    book_id = state["books"].get(room)
    if book_id not in books:
        same = [i for i, n in books.items() if n == name and i not in state["books"].values()]
        book_id = same[0] if same else None
    if book_id is None:
        book_id = api.call("POST", "books", {"name": name})["id"]
        print(f"  + книга «{name}»")
    elif books[book_id] != name:
        api.call("PUT", f"books/{book_id}", {"name": name})
        print(f"  ~ книгу перейменовано: «{books[book_id]}» → «{name}»")
    state["books"][room] = book_id
    save_state(state)
    return book_id


def enforce_book_access(api: Api, book_id: int, ours: list[dict]) -> None:
    """Книгу бачать лише її група й адміністратор. Ролі, додані вручну в інтерфейсі, зберігаються."""
    path = f"content-permissions/book/{book_id}"
    ids = {g["role_id"] for g in ours}
    other = [grant(p["role_id"], *(a for a in ("view", "create", "update", "delete") if p[a]))
             for p in api.call("GET", path)["role_permissions"] if p["role_id"] not in ids]
    api.call("PUT", path, {
        "role_permissions": ours + other,
        "fallback_permissions": {"inheriting": False, "view": False, "create": False, "update": False, "delete": False},
    })


def cmd_setup(env: dict, _args) -> None:
    groups, state, created, linked = load_groups(), load_state(), [], []
    domain = urlsplit(env["BASE_URL"]).hostname
    with AdminApi(env) as api:
        roles, users = api.all("roles"), api.all("users")
        service_role = ensure_role(api, roles, "lessons-service", "Службова: публікація уроків", SERVICE_PERMS)
        service = next((u for u in users if u.get("external_auth_id") == "lessons-service"), None)
        if service is None:
            service = api.call("POST", "users", {"name": "Записи уроків", "email": f"service@{domain}", "language": "uk",
                                                 "external_auth_id": "lessons-service", "roles": [service_role],
                                                 "password": secrets.token_urlsafe(32)})
        for room, name in groups.items():
            print(f"{name} ({room})")
            pupil = ensure_role(api, roles, f"lessons-pupil:{room}", f"{name}: учні", [])
            leader = ensure_role(api, roles, f"lessons-leader:{room}", f"{name}: ведучі", LEADER_PERMS)
            book = ensure_book(api, state, room, name)
            enforce_book_access(api, book, [grant(pupil, "view"), grant(leader, "view", "create", "update"),
                                            grant(service_role, "view", "create", "update", "delete")])
            shared = shared_user(users, room)
            fresh = shared is None
            if fresh:
                user = {"name": name, "email": f"{slug(room)}@{domain}", "language": "uk", "roles": [pupil],
                        "external_auth_id": f"shared:{room}", "password": new_password()}
                shared = api.call("POST", "users", user)
                created.append(user)
            if fresh or room not in state["links"]:
                new_link(env, state, room, shared["id"])
                linked.append(room)
    if not env.get("API_TOKEN"):
        save_env({"API_TOKEN": helper(env, "token", str(service["id"]), "lessons publish", "36500")})
    if linked:
        print("\nПосилання для входу груп (показати ще раз: sudo lessons link):")
        for room in linked:
            print(f"  {groups[room]}\n    {link_url(env, state, room)}")
    if created:
        print("\nСпільні логіни груп (паролі показано один раз, збережіть їх):")
        for u in created:
            print(f"  {u['name']}\n    логін:  {u['email']}\n    пароль: {u['password']}")
    gone = set(state["books"]) - set(groups)
    if gone:
        print("\nЄ в BookStack, але немає в groups.conf (нічого не видалено): " + ", ".join(sorted(gone)))


def require_room(room: str) -> None:
    if room not in load_groups():
        die(f"кімнати «{room}» немає в {GROUPS_FILE}")


def cmd_password(env: dict, args) -> None:
    require_room(args.room)
    with AdminApi(env) as api:
        user = shared_user(api.all("users"), args.room)
        if not user:
            die("спільного логіна ще немає: sudo lessons setup")
        pw = new_password()
        api.call("PUT", f"users/{user['id']}", {"password": pw})
    helper(env, "forget", str(user["id"]))
    print(f"логін:  {user['email']}\nпароль: {pw}")


def cmd_link(env: dict, args) -> None:
    groups, state = load_groups(), load_state()
    if args.new:
        if not args.room:
            die("вкажіть кімнату: sudo lessons link <кімната> --new")
        require_room(args.room)
        with AdminApi(env) as api:
            user = shared_user(api.all("users"), args.room)
            if not user:
                die("групу ще не створено: sudo lessons setup")
            pw = new_password()
            api.call("PUT", f"users/{user['id']}", {"password": pw})
        new_link(env, state, args.room, user["id"])
        print("Старі посилання й пароль більше не діють, усі пристрої групи вийшли.\n")
        print(f"посилання: {link_url(env, state, args.room)}\nлогін:     {user['email']}\nпароль:    {pw}")
        return
    if args.room:
        require_room(args.room)
    for room in [args.room] if args.room else groups:
        print(f"{groups[room]}\n  " + (link_url(env, state, room) if room in state["links"]
                                      else "ще немає: sudo lessons setup"))


def cmd_leader(env: dict, args) -> None:
    require_room(args.room)
    with AdminApi(env) as api:
        role = find_role(api.all("roles"), f"lessons-leader:{args.room}")
        if not role:
            die("групу ще не створено: sudo lessons setup")
        found = next((u for u in api.all("users") if u["email"].lower() == args.email.lower()), None)
        if args.action == "remove":
            if not found:
                die(f"користувача {args.email} немає")
            left = [r["id"] for r in api.call("GET", f"users/{found['id']}")["roles"] if r["id"] != role["id"]]
            api.call("PUT", f"users/{found['id']}", {"roles": left})
            print(f"{args.email} більше не веде «{load_groups()[args.room]}» (обліковий запис залишено)")
        elif found:
            if (found.get("external_auth_id") or "").startswith(("shared:", "lessons-service")):
                die("це службовий або спільний логін: ведучому потрібен особистий")
            have = [r["id"] for r in api.call("GET", f"users/{found['id']}")["roles"]]
            api.call("PUT", f"users/{found['id']}", {"roles": sorted({*have, role["id"]})})
            print(f"{args.email}: додано роль ведучого, пароль не змінено")
        else:
            if not args.name:
                die("вкажіть ім'я нового ведучого")
            pw = new_password()
            api.call("POST", "users", {"name": " ".join(args.name), "email": args.email, "language": "uk",
                                       "roles": [role["id"]], "password": pw})
            print(f"логін:  {args.email}\nпароль: {pw}   (ведучий може змінити його у своєму профілі)")


# --- записи -----------------------------------------------------------------
def load_sessions(env: dict) -> list[dict]:
    out = []
    for p in Path(env["RECORDINGS_DATA_DIR"], "sessions").glob("*/meta.json"):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if m.get("status") == "ready" and m.get("mixed"):
            m["file"] = p.parent / m["mixed"]["ogg"]
            if m["file"].is_file():
                out.append(m)
    return sorted(out, key=lambda m: m["start"], reverse=True)


def local_time(env: dict, m: dict) -> datetime:
    return datetime.fromtimestamp(m["start"], ZoneInfo(env.get("DISPLAY_TZ", "Europe/Berlin")))


def print_sessions(env: dict, sessions: list[dict], show_all: bool) -> list[dict]:
    """Номери сталі для обох списків: вони рахуються серед усіх записів."""
    groups, done, shown = load_groups(), load_state()["published"], []
    for n, m in enumerate(sessions, 1):
        page = done.get(m["id"])
        if page and not show_all:
            continue
        minutes = round(m["mixed"]["duration"] / 60)
        group = groups.get(m["group"], f"{m['group']} (немає в groups.conf)")
        print(f"{n:>4}  {local_time(env, m):%d.%m.%Y %H:%M}  {minutes:>4} хв  {group}"
              + (f"  → {page['url']}" if page else ""))
        shown.append(m)
    if not shown:
        print("Записів немає." if show_all or not sessions else "Нових записів немає (усі: sudo lessons list --all).")
    return shown


def cmd_list(env: dict, args) -> None:
    print_sessions(env, load_sessions(env), args.all)


def cmd_groups(env: dict, _args) -> None:
    state, sessions = load_state(), load_sessions(env)
    groups = load_groups()
    for room, name in groups.items():
        rec = sum(m["group"] == room for m in sessions)
        pub = sum(p["room"] == room for p in state["published"].values())
        book = "книга є" if room in state["books"] else "ще не створено (sudo lessons setup)"
        print(f"{name}  [{room}]  {book}; записів {rec}, опубліковано {pub}")
    unknown = sorted({m["group"] for m in sessions} - set(groups))
    if unknown:
        print(f"\nКімнати із записами, яких немає в {GROUPS_FILE}: " + ", ".join(unknown))


def to_m4a(src: Path, dst: Path, bitrate: str) -> None:
    # одне ядро й найнижчий пріоритет: конвертація не повинна заважати дзвінкам Galène
    r = subprocess.run(["nice", "-n", "19", "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "1", "-i", str(src),
                        "-vn", "-c:a", "aac", "-b:a", bitrate, "-movflags", "+faststart", str(dst)],
                       capture_output=True, text=True)
    if r.returncode:
        die(f"ffmpeg не зміг конвертувати запис: {r.stderr.strip()[-400:]}")


def page_html(url: str | None) -> str:
    player = f'<p><audio src="{html.escape(url)}" controls="controls" preload="metadata"></audio></p>' if url else ""
    return f"<h2>Запис</h2>{player}<h2>Конспект</h2><p>Конспект ще не додано.</p><h2>Матеріали</h2><p></p>"


def ensure_chapter(api: Api, book_id: int, when: datetime) -> int:
    name = f"{MONTHS[when.month - 1]} {when.year}"
    for item in api.call("GET", f"books/{book_id}")["contents"]:
        if item["type"] == "chapter" and item["name"] == name:
            return item["id"]
    return api.call("POST", "chapters", {"book_id": book_id, "name": name,
                                         "priority": when.year * 12 + when.month})["id"]


def publish(env: dict, m: dict, title: str, room: str, force: bool) -> None:
    groups, state = load_groups(), load_state()
    if room not in groups:
        die(f"кімнати «{room}» немає в {GROUPS_FILE}: додайте її та виконайте sudo lessons setup,\n"
            "або вкажіть групу явно: -r <кімната>")
    if room not in state["books"]:
        die("книгу групи ще не створено: sudo lessons setup")
    api, old = service_api(env), state["published"].get(m["id"])
    if old and not force:
        die(f"вже опубліковано: {old['url']}\n(ще раз: --force)")

    need = m["file"].stat().st_size * 6 + 500_000_000
    if shutil.disk_usage(env["BOOKSTACK_DIR"]).free < need or shutil.disk_usage(tempfile.gettempdir()).free < need:
        die("замало місця на диску")

    when = local_time(env, m)
    with tempfile.TemporaryDirectory(prefix="lessons-") as tmp:
        audio = Path(tmp) / f"{when:%Y-%m-%d_%H-%M}_{slug(room)}.m4a"
        print("Конвертую в M4A…", flush=True)
        to_m4a(m["file"], audio, env.get("AAC_BITRATE", "96k"))
        print(f"Завантажую {audio.stat().st_size / 1e6:.0f} МБ у «{groups[room]}»…", flush=True)
        page = api.call("POST", "pages", {"chapter_id": ensure_chapter(api, state["books"][room], when),
                                          "name": f"{when:%d.%m.%Y} · {title}", "html": page_html(None),
                                          # порядок за датою уроку, а не за датою публікації
                                          "priority": (when.day * 24 + when.hour) * 60 + when.minute})
        try:
            att = api.upload(page["id"], "Запис уроку " + audio.name, audio)
            page = api.call("PUT", f"pages/{page['id']}",
                            {"html": page_html(f"{env['BASE_URL']}/attachments/{att['id']}?open=true")})
        except BaseException:
            api.call("DELETE", f"pages/{page['id']}")   # не лишаємо групі сторінку без запису
            raise
    info = api.call("GET", f"books/{state['books'][room]}")
    url = f"{env['BASE_URL']}/books/{info['slug']}/page/{page['slug']}"
    state["published"][m["id"]] = {"room": room, "page_id": page["id"], "url": url}
    save_state(state)
    print(f"Опубліковано: {url}")
    if old:
        print(f"Попередня сторінка лишилася, видаліть її вручну, якщо не потрібна: {old['url']}")


def pick(sessions: list[dict], key: str) -> dict:
    if key.isdigit() and 1 <= int(key) <= len(sessions):
        return sessions[int(key) - 1]
    return next((m for m in sessions if m["id"] == key), None) or die(f"запису «{key}» немає: sudo lessons list")


def cmd_publish(env: dict, args) -> None:
    sessions = load_sessions(env)
    interactive = not getattr(args, "session", None)
    if interactive:
        if not print_sessions(env, sessions, False):
            return
        key = input("\nНомер запису (Enter — вийти): ").strip()
        if not key:
            return
    else:
        key = args.session
    m = pick(sessions, key)
    title = getattr(args, "title", None)
    if title is None and sys.stdin.isatty():
        title = input("Тема уроку (Enter — без теми): ").strip()
    publish(env, m, title or "Урок", getattr(args, "room", None) or m["group"], getattr(args, "force", False))


def main() -> None:
    ap = argparse.ArgumentParser(prog="lessons", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.set_defaults(func=cmd_publish)
    sub = ap.add_subparsers(metavar="команда")
    p = sub.add_parser("list"); p.add_argument("--all", action="store_true"); p.set_defaults(func=cmd_list)
    p = sub.add_parser("publish"); p.add_argument("session", nargs="?"); p.add_argument("-t", "--title")
    p.add_argument("-r", "--room"); p.add_argument("--force", action="store_true"); p.set_defaults(func=cmd_publish)
    sub.add_parser("groups").set_defaults(func=cmd_groups)
    sub.add_parser("setup").set_defaults(func=cmd_setup)
    p = sub.add_parser("password"); p.add_argument("room"); p.set_defaults(func=cmd_password)
    p = sub.add_parser("link"); p.add_argument("room", nargs="?"); p.add_argument("--new", action="store_true")
    p.set_defaults(func=cmd_link)
    p = sub.add_parser("leader"); p.add_argument("action", choices=["add", "remove"]); p.add_argument("room")
    p.add_argument("email"); p.add_argument("name", nargs="*"); p.set_defaults(func=cmd_leader)
    args = ap.parse_args()
    if os.geteuid() != 0:
        die("запускайте через sudo")
    try:
        args.func(load_env(), args)
    except ApiError as exc:
        die(str(exc))
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nСкасовано")


if __name__ == "__main__":
    main()

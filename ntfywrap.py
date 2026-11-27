import argparse
import base64
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime

def find_config():
    """config.json hleda vedle .exe (nebo vedle skriptu), pak v aktualni slozce."""
    if getattr(sys, "frozen", False):  # spusteno jako .exe (PyInstaller)
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    for d in (base, os.getcwd()):
        path = os.path.join(d, "config.json")
        if os.path.exists(path):
            return path
    return os.path.join(base, "config.json")


CONFIG_FILE = find_config()

# Barvy (Windows Terminal i bezne terminaly ANSI podporuji)
if os.name == "nt":
    os.system("")  # zapne ANSI escape sekvence v klasicke konzoli
C_DIAG = "\033[36m"
C_SENT = "\033[32m"
C_ERR = "\033[31m"
C_DIM = "\033[2m"
C_RST = "\033[0m"

print_lock = threading.Lock()


def out(text, color=""):
    with print_lock:
        # smaz aktualni radek s promptem, vypis zpravu, obnov prompt
        sys.stdout.write("\r\033[K" + color + text + C_RST + "\n> ")
        sys.stdout.flush()


def ts(epoch=None):
    t = datetime.fromtimestamp(epoch) if epoch else datetime.now()
    return t.strftime("%H:%M:%S")


def load_config(args):
    cfg = {}
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)

    def pick(arg, env, key, default=None):
        return arg or os.environ.get(env) or cfg.get(key) or default

    return {
        "server": pick(args.server, "NTFY_SERVER", "server", "https://ntfy.sh").rstrip("/"),
        "cmd": pick(args.cmd, "NTFY_CMD_TOPIC", "cmd_topic"),
        "diag": pick(args.diag, "NTFY_DIAG_TOPIC", "diag_topic"),
        "token": pick(args.token, "NTFY_TOKEN", "token"),
        "user": cfg.get("user"),
        "password": cfg.get("password"),
        "since": args.since,
        # prazdny seznam = povoleno vse
        "allowed": [c.strip() for c in cfg.get("allowed_commands") or [] if c.strip()],
        "custom": {k.lower(): v for k, v in (cfg.get("custom_commands") or {}).items()},
    }


def auth_headers(cfg):
    if cfg["token"]:
        return {"Authorization": "Bearer " + cfg["token"]}
    if cfg["user"] and cfg["password"]:
        raw = f'{cfg["user"]}:{cfg["password"]}'.encode()
        return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    return {}


def send(cfg, message):
    url = f'{cfg["server"]}/{cfg["cmd"]}'
    req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST",
                                 headers=auth_headers(cfg))
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
        out(f"[{ts()}] >> {message}", C_SENT)
    except urllib.error.HTTPError as e:
        out(f"[{ts()}] chyba odeslani: HTTP {e.code} {e.reason}", C_ERR)
    except Exception as e:
        out(f"[{ts()}] chyba odeslani: {e}", C_ERR)


def is_allowed(cfg, message):
    """Prikaz je povoleny, pokud se presne shoduje s polozkou allowed_commands,
    nebo pokud jeho prvni slovo odpovida polozce (napr. 'wake' povoli 'wake PC1')."""
    if not cfg["allowed"]:
        return True
    msg = message.lower()
    first = msg.split()[0]
    return any(msg == a.lower() or first == a.lower() for a in cfg["allowed"])


def send_checked(cfg, message):
    if is_allowed(cfg, message):
        send(cfg, message)
    else:
        out(f"[{ts()}] neplatny prikaz: '{message}' (neodeslano). "
            f"Povolene: {', '.join(cfg['allowed'])}  |  /help", C_ERR)


def show_help(cfg):
    lines = ["Vestavene: /help, /quit"]
    if cfg["allowed"]:
        lines.append("Prikazy pro ESP32: " + ", ".join(cfg["allowed"]))
    else:
        lines.append("Prikazy pro ESP32: cokoliv (allowed_commands je prazdne)")
    for name, c in cfg["custom"].items():
        desc = c.get("description") or f'{c.get("type")}: {c.get("target")}'
        lines.append(f"  {name:<12} {desc}")
    out("\n".join(lines), C_DIM)


def run_custom(cfg, name, args):
    c = cfg["custom"][name]
    kind = c.get("type")
    target = str(c.get("target", "")).replace("{args}", args).strip()
    try:
        if kind == "url":
            webbrowser.open(target)
            out(f"[{ts()}] otevreno: {target}", C_DIM)
        elif kind == "run":
            subprocess.Popen(target, shell=True)
            out(f"[{ts()}] spusteno: {target}", C_DIM)
        elif kind == "send":
            send_checked(cfg, target)
        else:
            out(f"[{ts()}] {name}: neznamy type '{kind}' (pouzij url / run / send)", C_ERR)
    except Exception as e:
        out(f"[{ts()}] {name}: chyba ({e})", C_ERR)


def handle_input(cfg, msg):
    if msg.startswith("/"):
        name, _, args = msg.partition(" ")
        name = name.lower()
        if name == "/help":
            show_help(cfg)
        elif name in cfg["custom"]:
            run_custom(cfg, name, args.strip())
        else:
            out(f"[{ts()}] neznamy prikaz {name}  |  /help", C_ERR)
    else:
        send_checked(cfg, msg)


def format_msg(m):
    parts = []
    if m.get("title"):
        parts.append(f'{m["title"]}:')
    parts.append(m.get("message", ""))
    if m.get("tags"):
        parts.append(C_DIM + "[" + ",".join(m["tags"]) + "]")
    return f'[{ts(m.get("time"))}] << ' + " ".join(parts)


def listen(cfg, stop):
    since = cfg["since"]
    last_id = None
    while not stop.is_set():
        url = f'{cfg["server"]}/{cfg["diag"]}/json'
        if last_id:
            url += f"?since={last_id}"  # po reconnectu doplnit zmeskane zpravy
        elif since:
            url += f"?since={since}"
        req = urllib.request.Request(url, headers=auth_headers(cfg))
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                for line in r:
                    if stop.is_set():
                        return
                    line = line.strip()
                    if not line:
                        continue
                    m = json.loads(line)
                    ev = m.get("event")
                    if ev == "open" and last_id is None:
                        out(f"[{ts()}] pripojeno k {cfg['diag']}", C_DIM)
                    elif ev == "message":
                        last_id = m.get("id")
                        out(format_msg(m), C_DIAG)
        except Exception as e:
            if stop.is_set():
                return
            out(f"[{ts()}] spojeni s diagnostikou preruseno ({e}), zkousim znovu za 5 s...", C_ERR)
            stop.wait(5)


def main():
    p = argparse.ArgumentParser(description="ntfy wrapper pro ESP32 (prikazy + diagnostika)")
    p.add_argument("--server")
    p.add_argument("--cmd", help="topic pro prikazy do ESP32")
    p.add_argument("--diag", help="topic s diagnostikou z ESP32")
    p.add_argument("--token")
    p.add_argument("--since", help="nacist historii diagnostiky, napr. 10m, 1h, all")
    cfg = load_config(p.parse_args())

    if not cfg["cmd"] or not cfg["diag"]:
        p.error("chybi topicy - zadej --cmd a --diag, nebo je dej do config.json")

    print(f"Server: {cfg['server']}")
    print(f"Prikazy -> {cfg['cmd']}   Diagnostika <- {cfg['diag']}")
    print("Napis prikaz a Enter pro odeslani. /help napoveda, /quit nebo Ctrl+C konec.\n")

    stop = threading.Event()
    threading.Thread(target=listen, args=(cfg, stop), daemon=True).start()

    try:
        sys.stdout.write("> ")
        sys.stdout.flush()
        for line in sys.stdin:
            msg = line.strip()
            if msg in ("/quit", "/exit", "/q"):
                break
            if msg:
                handle_input(cfg, msg)
            else:
                with print_lock:
                    sys.stdout.write("> ")
                    sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        print("\nKonec.")


if __name__ == "__main__":
    main()

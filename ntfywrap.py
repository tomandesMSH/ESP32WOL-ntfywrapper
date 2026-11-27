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

from prompt_toolkit import PromptSession
from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.completion import DynamicCompleter, WordCompleter
from prompt_toolkit.history import FileHistory
from prompt_toolkit.patch_stdout import patch_stdout


def app_dir():
    """Directory of the .exe (or the script)."""
    if getattr(sys, "frozen", False):  # running as .exe (PyInstaller)
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def find_config():
    """Look for config.json next to the .exe (or the script), then in the current directory."""
    for d in (app_dir(), os.getcwd()):
        path = os.path.join(d, "config.json")
        if os.path.exists(path):
            return path
    return os.path.join(app_dir(), "config.json")


CONFIG_FILE = find_config()
HISTORY_FILE = os.path.join(os.path.dirname(CONFIG_FILE), ".ntfywrap_history")
BUILTINS = ["/help", "/reload", "/quit"]
CONNECTION_KEYS = ("server", "cmd", "diag", "token", "user", "password")

# Colors (ANSI, supported by Windows Terminal and most terminals)
if os.name == "nt":
    os.system("")  # enables ANSI escape sequences in the classic console
C_DIAG = "\033[36m"
C_SENT = "\033[32m"
C_ERR = "\033[31m"
C_DIM = "\033[2m"
C_RST = "\033[0m"

print_lock = threading.Lock()
interactive = False  # True = prompt_toolkit UI, False = plain stdin (pipes, tests)
state = {"last_sent": 0.0, "last_diag": 0.0}


def out(text, color=""):
    with print_lock:
        if interactive:
            # patch_stdout prints this above the prompt and keeps what you're typing
            print(color + text + C_RST, flush=True)
        else:
            # clear the prompt line, print the message, redraw the prompt
            sys.stdout.write("\r\033[K" + color + text + C_RST + "\n> ")
            sys.stdout.flush()


def ts(epoch=None):
    t = datetime.fromtimestamp(epoch) if epoch else datetime.now()
    return t.strftime("%H:%M:%S")


def clean_list(value):
    return [c.strip() for c in value or [] if c.strip()]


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
        # empty list = everything allowed
        "allowed": clean_list(cfg.get("allowed_commands")),
        "confirm": clean_list(cfg.get("confirm_commands")),
        "timeout": float(cfg.get("response_timeout", 10) or 0),
        "custom": {k.lower(): v for k, v in (cfg.get("custom_commands") or {}).items()},
        "args": args,
    }


def auth_headers(cfg):
    if cfg["token"]:
        return {"Authorization": "Bearer " + cfg["token"]}
    if cfg["user"] and cfg["password"]:
        raw = f'{cfg["user"]}:{cfg["password"]}'.encode()
        return {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    return {}


def check_response(cfg, sent_at):
    # warn only if nothing arrived since this send and no newer command was sent
    if state["last_diag"] < sent_at and state["last_sent"] == sent_at:
        out(f"[{ts()}] no response from ESP32 within {cfg['timeout']:g} s", C_ERR)


def send(cfg, message):
    url = f'{cfg["server"]}/{cfg["cmd"]}'
    req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST",
                                 headers=auth_headers(cfg))
    try:
        sent_at = time.time()
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
        out(f"[{ts()}] >> {message}", C_SENT)
        if cfg["timeout"] > 0:
            state["last_sent"] = sent_at
            t = threading.Timer(cfg["timeout"], check_response, args=(cfg, sent_at))
            t.daemon = True
            t.start()
    except urllib.error.HTTPError as e:
        out(f"[{ts()}] send failed: HTTP {e.code} {e.reason}", C_ERR)
    except Exception as e:
        out(f"[{ts()}] send failed: {e}", C_ERR)


def matches(entries, message):
    """True if message exactly matches an entry, or its first word matches one
    (e.g. 'wake' matches 'wake PC1'). Case-insensitive."""
    msg = message.lower()
    first = msg.split()[0]
    return any(msg == e.lower() or first == e.lower() for e in entries)


def ask(question):
    if interactive:
        return pt_prompt(question)
    with print_lock:
        sys.stdout.write("\r\033[K" + question)
        sys.stdout.flush()
    return input()


def send_checked(cfg, message):
    if cfg["allowed"] and not matches(cfg["allowed"], message):
        out(f"[{ts()}] invalid command: '{message}' (not sent). "
            f"Allowed: {', '.join(cfg['allowed'])}  |  /help", C_ERR)
        return
    if cfg["confirm"] and matches(cfg["confirm"], message):
        try:
            answer = ask(f"Really send '{message}'? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("y", "yes"):
            out(f"[{ts()}] cancelled: '{message}'", C_DIM)
            return
    send(cfg, message)


def show_help(cfg):
    lines = ["Built-in: " + ", ".join(BUILTINS)]
    if cfg["allowed"]:
        lines.append("ESP32 commands: " + ", ".join(cfg["allowed"]))
    else:
        lines.append("ESP32 commands: anything (allowed_commands is empty)")
    if cfg["confirm"]:
        lines.append("Need confirmation: " + ", ".join(cfg["confirm"]))
    for name, c in cfg["custom"].items():
        desc = c.get("description") or f'{c.get("type")}: {c.get("target")}'
        lines.append(f"  {name:<12} {desc}")
    out("\n".join(lines), C_DIM)


def reload_config(cfg):
    try:
        new = load_config(cfg["args"])
    except Exception as e:
        out(f"[{ts()}] reload failed, keeping old config: {e}", C_ERR)
        return
    changed = [k for k in CONNECTION_KEYS if new[k] != cfg[k]]
    for k in ("allowed", "confirm", "timeout", "custom"):
        cfg[k] = new[k]
    out(f"[{ts()}] config reloaded", C_DIM)
    if changed:
        out(f"[{ts()}] restart required for server/topic/auth changes ({', '.join(changed)})", C_ERR)


def run_custom(cfg, name, args):
    c = cfg["custom"][name]
    kind = c.get("type")
    target = str(c.get("target", "")).replace("{args}", args).strip()
    try:
        if kind == "url":
            webbrowser.open(target)
            out(f"[{ts()}] opened: {target}", C_DIM)
        elif kind == "run":
            subprocess.Popen(target, shell=True)
            out(f"[{ts()}] started: {target}", C_DIM)
        elif kind == "send":
            send_checked(cfg, target)
        else:
            out(f"[{ts()}] {name}: unknown type '{kind}' (use url / run / send)", C_ERR)
    except Exception as e:
        out(f"[{ts()}] {name}: error ({e})", C_ERR)


def handle_input(cfg, msg):
    if msg.startswith("/"):
        name, _, args = msg.partition(" ")
        name = name.lower()
        if name == "/help":
            show_help(cfg)
        elif name == "/reload":
            reload_config(cfg)
        elif name in cfg["custom"]:
            run_custom(cfg, name, args.strip())
        else:
            out(f"[{ts()}] unknown command {name}  |  /help", C_ERR)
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
            url += f"?since={last_id}"  # after reconnect, fetch missed messages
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
                        out(f"[{ts()}] connected to {cfg['diag']}", C_DIM)
                    elif ev == "message":
                        last_id = m.get("id")
                        state["last_diag"] = time.time()
                        out(format_msg(m), C_DIAG)
        except Exception as e:
            if stop.is_set():
                return
            out(f"[{ts()}] diagnostics connection lost ({e}), retrying in 5 s...", C_ERR)
            stop.wait(5)


def is_quit(msg):
    return msg in ("/quit", "/exit", "/q")


def run_interactive(cfg):
    def completer():
        # rebuilt on every use, so /reload changes show up immediately
        return WordCompleter(BUILTINS + list(cfg["custom"]) + cfg["allowed"],
                             ignore_case=True, sentence=True)

    session = PromptSession(history=FileHistory(HISTORY_FILE),
                            completer=DynamicCompleter(completer),
                            complete_while_typing=False)
    with patch_stdout(raw=True):
        while True:
            try:
                msg = session.prompt("> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if is_quit(msg):
                break
            if msg:
                handle_input(cfg, msg)


def run_plain(cfg):
    sys.stdout.write("> ")
    sys.stdout.flush()
    while True:
        try:
            msg = input().strip()
        except (EOFError, KeyboardInterrupt):
            break
        if is_quit(msg):
            break
        if msg:
            handle_input(cfg, msg)
        else:
            with print_lock:
                sys.stdout.write("> ")
                sys.stdout.flush()


def main():
    global interactive
    p = argparse.ArgumentParser(description="ntfy wrapper for ESP32 (commands + diagnostics)")
    p.add_argument("--server")
    p.add_argument("--cmd", help="topic for commands to the ESP32")
    p.add_argument("--diag", help="topic with diagnostics from the ESP32")
    p.add_argument("--token")
    p.add_argument("--since", help="load diagnostics history, e.g. 10m, 1h, all")
    cfg = load_config(p.parse_args())

    if not cfg["cmd"] or not cfg["diag"]:
        p.error("missing topics - pass --cmd and --diag, or set them in config.json")

    print(f"Server: {cfg['server']}")
    print(f"Commands -> {cfg['cmd']}   Diagnostics <- {cfg['diag']}")
    print("Type a command and press Enter to send. Tab completes, Up/Down for history.")
    print("/help for help, /quit or Ctrl+C to exit.\n")

    interactive = sys.stdin.isatty() and sys.stdout.isatty()

    stop = threading.Event()
    threading.Thread(target=listen, args=(cfg, stop), daemon=True).start()

    try:
        (run_interactive if interactive else run_plain)(cfg)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        print("\nBye.")


if __name__ == "__main__":
    main()

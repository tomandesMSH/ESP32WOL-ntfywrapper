# ESP32WOL ntfy wrapper

A small terminal app for talking to an ESP32 over [ntfy](https://ntfy.sh).
an extension for the [ESP32WOL](https://github.com/tomandesMSH/ESP32WOL) project. uses two topics:

- **command topic**: what you type is sent to the ESP32
- **diagnostics topic**: messages from the ESP32 are printed live

Python, with [prompt_toolkit](https://github.com/prompt-toolkit/python-prompt-toolkit) as the only dependency.

## Quick start

1. Copy `config.example.json` to `config.json` and fill in your topics.
2. Install the dependency: `pip install -r requirements.txt`
3. Run it: `python ntfywrap.py`

or, download the built executable [here](https://github.com/tomandesMSH/ESP32WOL-ntfywrapper/releases/latest)
(put `config.json` next to `ntfywrap.exe` and double-click it.)
Type a command and press Enter. `/help` lists available commands, `/quit` or Ctrl+C exits.

- **Tab** completes allowed commands and `/` shortcuts.
- **Up/Down** browse command history (saved to `.ntfywrap_history` next to `config.json`).
- `/reload` re-reads `config.json` without restarting.

Output colors: diagnostics from the ESP32 in cyan, sent commands in green, errors in red.

## Configuration

`config.json` should be located next to the `.exe` / `ntfywrap.py`, in the current
working directory. (gitignored because it contains your topics and credentials.)

| Key                     | Meaning                                                                     |
| ----------------------- | --------------------------------------------------------------------------- |
| `server`              | ntfy server URL. Default `https://ntfy.sh`.                               |
| `cmd_topic`           | Topic the ESP32 listens on for commands. **Required.**                |
| `diag_topic`          | Topic the ESP32 publishes diagnostics to. **Required.**               |
| `token`               | ntfy access token (`tk_...`) for protected topics. Optional.              |
| `user` / `password` | Basic auth for protected topics, used only if `token` is empty. Optional. |
| `allowed_commands`    | Whitelist of commands that may be sent to the ESP32.                        |
| `confirm_commands`    | Commands that ask `Really send ...? [y/N]` before sending. Same matching as `allowed_commands`. |
| `response_timeout`    | Seconds to wait for any diagnostics message after sending a command before warning `no response from ESP32`. `0` turns it off. Default `10`. |
| `custom_commands`     | Local `/` shortcuts.                                                      |

### Allowed commands

A command is sent only if it matches an entry exactly or its first word matches an entry
(`wake` also allows `wake PC1`). Matching is case-insensitive. Anything else is rejected
locally and never sent. If the list is empty or missing, everything is allowed.

### Custom commands

Each shortcut has a `type`, a `target` and an optional `description`:

| Type     | What it does                                                          |
| -------- | --------------------------------------------------------------------- |
| `url`  | Opens `target` in the default browser.                              |
| `send` | Sends `target` to the ESP32 (must still pass `allowed_commands`). |
| `run`  | Runs `target` as a local shell command.                             |

`{args}` in `target` is replaced by whatever you type after the shortcut, e.g.
`"target": "https://duckduckgo.com/?q={args}"` with `/search esp32`.

`run` executes whatever is in the config, so only put commands there you trust.

### Reloading

`/reload` applies changes to `allowed_commands`, `confirm_commands`, `response_timeout` and
`custom_commands` immediately. Changes to `server`, topics or credentials need a restart.
If `config.json` has an error, the old config is kept.

### Command-line options

Arguments override environment variables, which override `config.json`.

| Option       | Env variable        | Description                                                      |
| ------------ | ------------------- | ---------------------------------------------------------------- |
| `--server` | `NTFY_SERVER`     | ntfy server URL                                                  |
| `--cmd`    | `NTFY_CMD_TOPIC`  | command topic                                                    |
| `--diag`   | `NTFY_DIAG_TOPIC` | diagnostics topic                                                |
| `--token`  | `NTFY_TOKEN`      | access token                                                     |
| `--since`  |                     | load diagnostics history on start, e.g. `10m`, `1h`, `all` |

## Notes

- If the diagnostics connection drops, the app reconnects every 5 s and fetches missed messages.
- Diagnostic messages are printed above the input line, so what you are typing stays intact.
- Any diagnostics message counts as the response for `response_timeout`.
- When input is piped (not a terminal), the app falls back to plain line input without
  history and completion.

## Building the .exe

```
pip install -r requirements.txt pyinstaller
python -m PyInstaller --onefile --console --name ntfywrap --distpath dist --workpath build --specpath build --noconfirm ntfywrap.py
```

The result is `dist
tfywrap.exe`. Put your `config.json` next to it.

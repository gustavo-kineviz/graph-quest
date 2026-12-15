# Graph Quest

https://github.com/user-attachments/assets/d88f8d01-7aee-460c-ab72-e3005ceec8f7

See Claude Code sessions and subagents alongside Codex CLI sessions on one live map. Choose a CLI and model in **+ New chat**.

Each session is a node in a ring with the tools it just used and the subagents it
spawned. A comet flies on every tool call and an envelope on every prompt and reply.
Click a session to read its chat, answer it, queue the next message, stop it, or end
it. Sessions show up as pixel-art heroes and subagents as their familiars, from free
CC0 packs that ship with the repo. Everything stays on your machine.

![Three Claude Code sessions working, one with a subagent, on the Graph Quest map](docs/screenshot.png)

The map is drawn with [kineviz.gl](https://gl.kineviz.com), Kineviz's GPU graph
library for the browser.

## Requirements

| | Linux | macOS | Windows |
|---|---|---|---|
| Python 3.10+ | yes | yes | yes (`py`) |
| Claude Code | yes | yes | yes |
| Codex CLI (beta) | kitty or tmux | unavailable | unavailable |
| Live map, activity, stats | yes | yes | yes |
| Chat tab: read a session | yes | yes | yes |
| Reply, queue, stop, end from the page | kitty or tmux | kitty or tmux | use WSL (Linux column) |
| **+ New chat** | kitty or tmux | kitty or tmux | Windows Terminal (reply in its tab) |

Developed and tested on Linux. The macOS and Windows paths are written from each
platform's docs and not yet tested on those machines; issues welcome.

Node.js 18+ is needed once, to build the map (`viewer/map/`). The built bundle is not
in the repo because it includes kineviz.gl, which has its own licence.

## Quickstart

```bash
git clone <this repo> graph-quest && cd graph-quest
(cd viewer/map && npm install && npm run build)   # builds viewer/static/map.js
python3 install.py          # Claude Code only. Adds the recording hook to ~/.claude/settings.json (backup made)
python3 viewer/server.py    # then open http://127.0.0.1:47811/
```

Start a new Claude Code session (sessions opened before the install aren't recorded)
and it appears on the map within a second.

`viewer/open.sh` starts the server if needed and opens the map in its own app window
(Linux, macOS). On Windows use `py install.py` and `py viewer\server.py`.

To reply from the page, run your sessions in **kitty** with remote control on, or
inside **tmux** (see [Terminals](#terminals)).

## Choose your AI

On Linux, start the viewer with the signed-in `codex` executable on its PATH.
For Codex alone, skip the Claude hook installer. Select **+ New chat**,
**Codex (CLI default)** and an existing folder under your home directory.
An optional chat name becomes the first prompt. Leave it blank to start
without sending anything. Complete initial sign-in and project trust in the
terminal. The viewer tracks launches it registers, using Linux process IDs
and start times. It cannot discover arbitrary open Codex terminals.

The following example replaces the model list in the configuration below.
Use unique IDs. Replace the sample model names with ones your account supports.

```json
{
  "host_label": "Workstation",
  "models": [
    {"id": "sonnet", "label": "Claude Sonnet"},
    {"id": "codex", "engine": "codex", "label": "Codex default"},
    {"id": "your-model-id", "engine": "codex", "label": "Codex custom"}
  ]
}
```

The viewer adds the reserved `codex` choice automatically when it detects
the CLI on Linux. Other Codex IDs go to `--model`. Entries without an engine
use Claude Code. The host label identifies the viewer running the session.

### Codex behavior and privacy

* With silent hooks the viewer tries local Codex metadata under `CODEX_HOME`
  (default `~/.codex`). It uses the current SQLite history schema, session
  index and recent token counts for status, titles and context. Version
  changes, missing data or ambiguous matches can leave fields unavailable.
  A working status animates the sprite in every layout, including Radial.
* For optional event tracking, configure trusted Codex hooks to run
  `python3 /absolute/path/to/viewer/codex_sessions.py` on SessionStart,
  UserPromptSubmit, PreToolUse, PermissionRequest, Stop and SessionEnd.
  The launcher supplies `GRAPH_QUEST_PID`. The event log contains metadata
  such as working directory, event and tool name. Chat reads visible messages
  on demand. Keep viewer access limited to people you trust with those chats.
* The optional `codex_history_cwd` setting exposes saved user threads from
  one exact folder to viewer clients, including earlier messages and progress.
  Leave it unset for launch-only mode. Resume and focus require kitty.
  Text replies and one-time command decisions depend on the terminal showing
  a recognized prompt. Handle other requests in the CLI. Claude queue,
  attachment and stop controls do not apply to Codex.
* **Continue in fresh chat** opens an editable draft from up to four recent
  messages. Review it before sending. **Archive here** hides a chat in this
  browser. **Close without log** exits a live session or hides a saved one
  across clients. It leaves Codex history intact. With project history and
  `codex_log_dir` configured, a connected session can also write a Markdown
  summary. The viewer checks for a matching receipt and final reply before closing.

### Add a provider

For an Anthropic-compatible API, use Claude Code with kitty. Add a model
with `"provider": "openrouter"` and its endpoint model ID. Set
`OPENROUTER_API_KEY` in the viewer environment. For another endpoint, add
a named entry to `providers` with `base_url`, `label` and `key` (the name of
an environment variable). Reference that name from the model's `provider`.
Keep credentials outside the JSON. The endpoint receives your requests
and may bill separately. Compatibility depends on the provider.

A new CLI needs code for launch, inventory, chat and supported actions
in `viewer/server.py`, plus UI capability checks. Follow the Codex modules
and add synthetic fixtures. Run `python3 -m unittest discover`,
`node test_polling.cjs` and `node test_mobile.cjs` from `viewer/` on Linux
with Chrome installed. Rebuild the map after JSX changes.

## What you can do

- **Map.** You on top, sessions in a row, subagents below. Orbit = working, yellow
  pulse = waiting for you, grey = idle, orange = a tool failed. Drag to pan, wheel to
  zoom, drag a node to move it, `F` to fit, `L` to switch layout, right-click a
  session for Rename, Open chat, Focus, End session, Pin.
- **Chat tab.** The session's recent messages, read from its transcript on demand.
  **Send** types into the session. While it works, the button reads **Queue**: Claude
  Code picks the message up as soon as it can. **Stop** presses Esc and clears the
  input box, so your next message starts clean. Files dropped or pasted are saved
  and their path is sent.
- **+ New chat.** Pick a model, a folder and a name; it starts in the background
  (minimized kitty window, detached tmux session, or a Windows Terminal tab).
- **End session.** Types your end command (for example `/exit`, or a skill that
  writes a summary first), then closes the session once it finishes. If the last
  reply asks you something, it waits for your answer.
- **Context gauge.** A bar under each session shows how full its context is: grey,
  amber past 150k tokens, red past 250k. The side card and the panel show the number.
- **Compact.** In the session panel, types `/compact` into the session. It turns red
  when the gauge does.
- **Timeline / Failures.** Every event, filtered to the selected session.

## Token efficiency

Every API call re-sends the whole conversation. Most of it is a cache read, but
it is still paid on every call, so the cost per turn grows with context size: a
turn at 300k reads about ten times what the same turn reads at 30k. Long chats that
never compact are usually the biggest line on the bill, not the replies.

The map makes that visible, and `summary.py` measures it:

```
python3 summary.py              # last 7 days
python3 summary.py --red 200000 # what counts as an oversized context
python3 summary.py --tail 30    # last 30 raw events
```

It prints output tokens, an estimate of context re-read (calls x context, per
turn), the sessions that re-read the most, how many went past the red line without
compacting, agents and tools used, and failures that repeat (each one is an extra
turn). On the author's first week: 12 of 224 sessions passed 250k, 11 never
compacted, and those 12 held about half of all re-read context.

What helps, roughly in order:

1. **Compact or start fresh at the red line.** `/compact` keeps a summary; a new chat
   with a two-line handoff is often cheaper still.
2. **One task per chat.** A new task in an old chat pays for all the old context.
3. **Send reading to subagents.** A subagent's file reads stay in its own context;
   only its answer comes back. A read-only search agent (Explore) is cheaper than a
   general-purpose one for "find where X is".
4. **Fix repeated failures.** A command that fails the same way every session is a
   wasted turn each time; `summary.py` lists them.
5. **Prefer text over screenshots** in browser automation when the text is enough.

## Make it yours

All personal settings live in one file outside the repo,
`~/.config/agent-harness/config.json` (or the path in `$AGENT_HARNESS_CONFIG`).
Every key is optional:

```json
{
  "port": 47811,
  "end_command": "/exit",
  "terminal": "tmux",
  "models": [
    {"id": "claude-opus-5-5", "label": "Opus 5.5"},
    {"id": "claude-sonnet-5-5", "label": "Sonnet 5.5"}
  ],
  "titles_dir": "~/.cache/my-session-titles",
  "sprite_pack": "ninja-adventure",
  "sprites_dir": "~/.config/agent-harness/sprites",
  "agent_sprites": {"Explore": "Owl", "general-purpose": "Knight"},
  "ctx_warn": 150000,
  "ctx_red": 250000,
  "extras_dir": "~/my-graph-quest-extras",
  "remote": {"host": "my-box.my-tailnet.ts.net:8462", "login": "me@example.com"}
}
```

| Key | What it does |
|---|---|
| `port` | Where the page is served (127.0.0.1 only). |
| `end_command` | What **End session** types. Unset = no End button. |
| `terminal` | What **+ New chat** opens: `kitty`, `tmux` or `wt`. Unset = the first one installed. |
| `models` | The model list in **+ New chat**. |
| `titles_dir` | Optional folder with one file per session id holding a title, for sessions you didn't name. |
| `sprite_pack` | Default character pack: a folder name in `sprites/`, `mixed`, or `custom` (below). |
| `sprites_dir` | Your own characters (below). |
| `agent_sprites` | Which character each subagent type gets. |
| `ctx_warn`, `ctx_red` | Context size (tokens) where the gauge turns amber and red. Defaults 150000 and 250000. |
| `extras_dir` | Your own tabs and server add-ons (below). |
| `remote` | Phone access through a proxy (below). |

Command-line flags (`--port`, `--end-command`, `--titles`, `--remote-host`,
`--remote-login`) override the file.

### Characters

Three free CC0 packs ship in `sprites/`, so the map has characters out of the box:

| Pack | By | Characters |
|---|---|---|
| [Ninja Adventure](https://pixel-boy.itch.io/ninja-adventure-asset-pack) (default) | pixel-boy and AAA | 6 heroes, 3 familiars |
| [Tiny RPG Forest](https://ansimuz.itch.io/tiny-rpg-forest) | ansimuz | forest hero, treant, mole |
| [Old Hero](https://atari-boy.itch.io/oldherocharacter) and [Skull Wolf](https://atari-boy.itch.io/skull-wolf-pixel-art) | Atari Boy | old hero, skull wolf |

Pick one from the **Characters** menu above the map, or *All packs (mixed)*. **Shuffle**
deals everyone a new character from the same pack. Both choices are kept in your
browser. Set a default with `"sprite_pack": "tiny-rpg-forest"` in the config.

To use your own characters, put sprite strips in `sprites_dir`, one PNG per character
(frames side by side), plus a `manifest.json`. They show up in the menu as *My sprites*
(and become the default). Copy a folder from `sprites/` to start from a working example:

```json
{
  "Knight": {"w": 32, "h": 32, "f": 8, "role": "party", "battle": [0, 1, 2, 3], "walk": [4, 5, 6, 7]},
  "Owl":    {"w": 16, "h": 16, "f": 4, "role": "npc",   "battle": [0, 1, 2, 3], "walk": [0, 1, 2, 3]}
}
```

`w`/`h` = frame size, `f` = frame count, `role`: `party` characters go to sessions
(no two live sessions share one), `npc` characters to subagents. Frame lists (indexes
into the strip):

| Key | Plays |
|---|---|
| `idle` | optional single frame while it stands (default `0`) |
| `battle` | looped while it works |
| `walk` | while you drag it |
| `atk` | optional, once every few seconds while it works |
| `cast` | optional, on a session when it spawns a subagent |
| `summon` | optional, on a subagent as it appears (after the circle) |
| `rise` | optional flag (`true`): the subagent rises out of the ground instead |

Optional extras: a `SummonFx` entry (`w`, `h`, `f`, and `base` = pixels from the
bottom of its frame to the ground line) is the magic circle drawn when a subagent
appears, and a `you.png` replaces the "You" node.

Where to get sprites (check each pack's licence before you share screenshots or
videos):

- [Ninja Adventure](https://pixel-boy.itch.io/ninja-adventure-asset-pack), by pixel-boy and AAA: CC0, free, a full cast.
- [Tiny RPG Forest](https://ansimuz.itch.io/tiny-rpg-forest), by ansimuz: CC0, free.
- [Old hero](https://atari-boy.itch.io/oldherocharacter) and [Skull Wolf](https://atari-boy.itch.io/skull-wolf-pixel-art), by Atari Boy: CC0, free.
- [8 Directional Knight](https://hormelz.itch.io/8-directional-knight), by Hormelz: CC0, pay what you want.
- [Tiny RPG Character Asset Pack](https://zerie.itch.io/tiny-rpg-character-asset-pack), by Zerie: paid; fine on your own machine, not for re-uploading.
- [CC0 characters on itch.io](https://itch.io/game-assets/assets-cc0/tag-characters) and [free pixel art on itch.io](https://itch.io/game-assets/free/tag-pixel-art): hundreds more.
- [The Spriters Resource](https://www.spriters-resource.com/): sheets from published games. Keep those on your own machine; don't publish them.

### Your own tabs

`extras_dir` can hold an `extras.py` that the server loads at start:

```python
TABS = [{"id": "mytab", "label": "My tab", "script": "mytab.js"}]   # a browser bundle in extras_dir
ROUTES = {"/mytab/data": lambda query: (200, {"hello": "world"})}  # GET endpoints for it
def cards(): return [{"title": "Backup running", "tag": "nas", "since": 1765400000, "detail": "42%"}]  # side panel
def start(): pass                                                  # background threads, if any
```

A tab gets a header button and a `<div id="mytab">` to render into. Its script is
served at `/extras/<tab id>.js`; nothing else in the folder is served.

### Phone access

The server only listens on 127.0.0.1. To use it from your phone, put a reverse proxy
in front (for example `tailscale serve --bg --https=8462 http://127.0.0.1:47811`),
set `remote.host` to the address the proxy forwards, and set a PIN:

```bash
python3 viewer/server.py --set-pin
```

Remote requests get the page without a key; the PIN trades for one kept on the
phone. Five wrong PINs lock it for 15 minutes; a new PIN revokes every phone. With
`remote.login`, the proxy must also forward that `Tailscale-User-Login`.

## Terminals

**kitty** (Linux, macOS): add to `kitty.conf`, then open new windows:

```
allow_remote_control socket-only
# Linux:
listen_on unix:@kitty-{kitty_pid}
# macOS (instead of the line above):
# listen_on unix:/tmp/kitty-{kitty_pid}
```

**tmux** (Linux, macOS, WSL): nothing to set up. Run `claude` inside tmux and the
page can type into it. `"terminal": "tmux"` makes **+ New chat** start detached
tmux sessions (`tmux attach` to see one).

**Windows:** the map and Chat tab work natively. Typing into a session needs kitty or
tmux, so for the full experience run Claude Code and this server inside WSL.

Sessions in any other terminal still show on the map; reply in their own window.

## Run it in the background

Linux (systemd user unit), save as `~/.config/systemd/user/graph-quest.service`:

```ini
[Unit]
Description=Graph Quest
[Service]
ExecStart=/usr/bin/python3 /path/to/graph-quest/viewer/server.py
Restart=on-failure
[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now graph-quest.service
```

macOS: a LaunchAgent with the same command, or `nohup python3 viewer/server.py &`.

## Privacy

The hook writes one line per event to `~/.local/share/agent-harness/events.jsonl`
(or `$AGENT_HARNESS_DIR`): time, event, session, folder, agent, tool, token counts,
and a short target per tool call. The target is a file path, URL, search pattern or
query (up to 140 characters), a command's description or, without one, its first 90
characters, a subagent's type and description, or a task subject. Failed calls also
keep the first 160 characters of the error. Tokens, keys and passwords in those are
masked.

It never stores your prompts (only their length), file contents, tool output or model
answers.

The Chat tab reads a session's transcript on demand and keeps nothing. Every action
(POST) and the Chat tab need a per-install token embedded in the page plus a
matching Host/Origin, so another website can't drive or read them; the other
read-only endpoints check the Host. `AGENT_HARNESS_ONLY_CWD=/some/folder` shows only
sessions inside that folder (handy for screen recordings).

## Uninstall

```bash
python3 install.py --uninstall
rm -rf ~/.local/share/agent-harness ~/.config/agent-harness
```

Screenshot characters: [Ninja Adventure](https://pixel-boy.itch.io/ninja-adventure-asset-pack) by pixel-boy and AAA (CC0).

## Licence

MIT for the code in this repo (see `LICENSE`). The character packs in `sprites/` are
CC0 1.0 by their authors (credits in each folder's `CREDITS.md`). kineviz.gl is not in the repo; `npm install` fetches it, and it has its own licence (free for noncommercial use; see below).

## Built with

- [kineviz.gl](https://gl.kineviz.com) (`@kineviz/gl`): the map, trips, rings and
  labels. Installed from npm by the build step, so the bundle you build on your machine
  includes it. kineviz.gl has its own licence, free for noncommercial use; business use
  needs a licence from Kineviz. See the `LICENSE` file inside `node_modules/@kineviz/gl/`.
- React, three.js, esbuild. The Python side uses only the standard library.

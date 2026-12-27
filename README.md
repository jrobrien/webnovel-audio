# webnovel-audio

Turn web-serial fiction (Royal Road) into good multi-voice audiobooks, and keep a
clean text archive of every chapter while you're at it. Offline, batch, CPU-only —
no GPU, no cloud, no account required.

- **Multi-voice narration** — narrator + a distinct internal-monologue voice +
  per-character dialogue casting + a "system" voice for LitRPG status boxes + a
  band-limited voice pool for livestream "chat" overlays, each with its own
  post-processing chain.
- **Rule-based dialogue attribution** — explicit tags, pronoun + gender, sticky
  continuations, descriptive referents ("the old woman"). No model download; every
  decision is visible and overridable in config.
- **Library** — track a series, `sync` renders every new chapter past where you
  left off; drive it from the CLI or a **Tcl/Tk control UI**.
- **Provider seam** — Royal Road + local files today; a new source (webnovel.com,
  usenet/mbox, …) is one class producing the shared `Document`.
- **Three outputs per chapter** — mastered Opus, a **readable Markdown** copy
  (decoys stripped, structure kept, YAML provenance — feeds `pandoc … -o epub`),
  and the internal narration script.
- **Listening** — a **web player** served from the same machine (no login,
  remembers your place, counts what's new, plays on chapter after chapter; best on a
  desktop), per-series **podcast RSS feeds** (real dates, durations, cover art, HTTP
  Range) for podcast apps such as AntennaPod, the way to listen on a phone with the
  screen off, or a chapterised **`.m4b`**.
- **Faithful text handling** — anti-piracy decoy paragraphs removed, LitRPG
  number/stat normalization, and one pronunciation table that covers both names
  the g2p mangles (`Montgomery`, `Eleanor`) and heteronyms the grammar decides
  (`live`/VERB vs `live`/ADJ), with per-series rules layered on top.

Built for and tuned on an AMD Ryzen 7 8745HS / Radeon 780M laptop (no CUDA).
Rendering is not realtime — a ~2,800-word chapter is ~17 min of audio in ~3–5 min
wall. Architecture and design notes: [`docs/DESIGN.md`](docs/DESIGN.md).
Setup, deployment, automation, troubleshooting: [`SETUP.md`](SETUP.md).

## Requirements

- Linux, Python **3.12+** — [`uv`](https://docs.astral.sh/uv/) prefers your
  distribution's (`tk` must be installed alongside it, for the control UI)
- `ffmpeg` on `PATH`
- optional: `qrencode` (`serve` prints a scannable QR), `pandoc` (Markdown → EPUB)

## Quick start

```sh
git clone <this-repo> ~/Projects/webnovel-audio && cd ~/Projects/webnovel-audio
uv sync                 # venv + deps (incl. POS tagger) + Kokoro TTS
uv run webnovel-audio models fetch     # ~400 MB, once
cp config.example.toml config.toml
```

### From the command line

```sh
# 1. track it (metadata only — no chapter downloads)
uv run webnovel-audio series add --url <royal-road-fiction-url>

# 2. pull + parse the first 10 (cheap: ~25 s, almost all politeness delay)
uv run webnovel-audio fetch --target <slug> --range 1-10
uv run webnovel-audio parse --target <slug> --range 1-10

# 3. see what needs configuring, then apply what you want
uv run webnovel-audio check --target <slug> --range 2-10   # report only, writes nothing
uv run webnovel-audio cast update --scope <slug> --range 2-10   # add the speakers it found
uv run webnovel-audio cast edit --scope <slug>     # adjust voices by ear
uv run webnovel-audio lex edit --scope <slug>      # fix pronunciations

# 4. render (the only expensive step, ~3–5 min/chapter)
uv run webnovel-audio render --target <slug> --range 1-10

# 5. listen
uv run webnovel-audio serve                    # http://<this-machine>:8080/  (the web player)
```

Then the steady state is one command — `webnovel-audio sync` pulls, parses and
renders everything new across every enabled series, after showing you how much
CPU that will cost. When a new character shows up 40 chapters later, drop back to step 3
with `cast update --scope <slug> --range 50-55`; it only ever *adds* speakers, never rewrites
the ones you've tuned.

### From the control UI

```sh
uv run webnovel-audio ui
```

The same steps in one window — series across the top, chapters bottom-left, a
notebook bottom-right (Cast, Lexicon, Markdown, Log). Select chapters and
right-click to run `fetch` / `parse` / `render` over exactly that
selection; double-click to play one.

![the control UI](docs/img/ui.png)

It shells the same CLI and parses its `--json`, with no DB or network access
of its own — so every capability here is one you also have from a terminal.
Full details in [Control UI](#control-ui) below.

### From the web player

`serve` is also a player. Open `http://<this-machine>:8080/` on a phone or a
computer (Chrome or any Chromium browser; the audio is Opus) — `serve` prints a
QR code for it, and a second one for your Tailscale address if you set
`tailnet_url`.

<p align="center">
  <img src="docs/img/web-player-guest.jpg" alt="The web player on a phone, as a guest: the library grid, then a series page with a collapsed podcast panel and the chapter list" width="640">
</p>

- **No login.** The first visit asks *Who's listening?* — pick or add a name, or
  choose *Just browsing* (the whole library, nothing saved).
- **Your place follows you.** Per series it keeps where you are now and the
  furthest chapter you have reached, on the server, so it follows you between
  devices and between the LAN and Tailscale addresses. Going back to an older
  chapter moves *where you are* but not *furthest*; **Back to #N** jumps back.
- **What's new.** Each series shows how many chapters lie beyond your furthest,
  and the count grows when you refresh or come back to the tab.
- **Plays on its own.** Chapters continue one after another, with media-key and
  lock-screen controls, ±15/+30 s, speed and a sleep timer. **On a phone with the screen
  off it stops at the end of the chapter** (play goes on to the next): Chrome on Android
  starts a chapter in the background without its lock-screen player and has played it
  silently while reporting "playing", which also moved your place on through chapters
  nobody heard. For screen-off listening on a phone, use the **podcast feed** in
  AntennaPod, a real app with a background player.
- **Playback log.** The home page's **Playback log** (`#/log`) records what the player saw
  (play, pause, stalls, errors, the screen going off and on). It is sent to the server by
  itself after playback stops or fails, or with **Send**, and kept under
  `~/.local/state/webnovel-audio/playback-logs/` (newest 50).
- **Podcast apps too.** Each series page has a **Podcast feed** panel with the
  feed URL, *Add to AntennaPod* and *Copy URL*.

Removing someone is a command, not a button: `webnovel-audio profile list`
shows who has a place saved, `profile remove <name>` deletes a name and the
places it saved (it asks first; `-y` skips that, `-n` previews), and
`profile add <name>` creates one ahead of time. A browser that still remembers a
removed name quietly falls back to guest. Forgetting a series
(`series forget`) removes its saved places too.

## The pipeline

Each stage is separately runnable, idempotent, and resumable. Everything before
`render` is effectively free, which is the point: get the configuration right
while iteration costs milliseconds, not minutes.

```mermaid
flowchart TD
    A["series add --url &lt;url&gt; [--from N]"] --> DB[("state.db<br/>series + chapter list")]
    DB --> F["fetch --target &lt;t&gt; [--range R]"]
    F --> RAW[/".raw/&lt;id&gt;.html"/]
    RAW --> P["parse --target &lt;t&gt; [--range R]"]
    P --> MD[/"NNN-slug.md<br/>blocks + provenance"/]
    MD --> CK["check --target &lt;t&gt; [--range R]"]
    CK --> REP{{"report — writes nothing<br/>cast · heteronyms · unknown names"}}
    REP --> AP["cast update --scope &lt;slug&gt; [--range R]<br/>lex add · lex ignore"]
    AP --> CFG[/"&lt;bundle&gt;/config.toml<br/>&lt;bundle&gt;/lexicon.csv"/]
    CFG --> ED["cast edit · lex edit<br/>pron · tagger test · voices demo"]
    ED --> R["render --target &lt;t&gt; [--range R]"]
    MD --> R
    LEX[/"_base.csv + &lt;bundle&gt;/lexicon.csv<br/>surface · pos · respell"/] --> R
    TAG(["spaCy POS tagger<br/>required"]) --> R
    R --> OP[/"NNN-slug.opus<br/>+ NNN-slug.segments.json"/]
    OP --> D["serve · feed · book · archive"]
    D -.-> HP(["hear a problem"])
    HP -.-> ED
```

| stage | cost per chapter | network | writes |
|---|---|---|---|
| `series add` | one page | yes | DB rows |
| `fetch` | ~2.5 s (politeness delay, not work) | **yes** | `.raw/<id>.html` |
| `parse` | ~30 ms | no | `chapters/NNN-slug.md` |
| `check` | ~50 ms | no | nothing — report only (`cast update` / `lex add` apply) |
| `render` | cold: ~40 s per 3.6 min of audio (88% TTS). Re-rendering a mostly-cached chapter: **~3 s** (mastering overlapped with the next chapter's synthesis) | no | `chapters/NNN-slug.opus` |

`sync` is just `series refresh` + `render` with an implicit range, over every
enabled series — the daily driver, not a special code path.

### How `sync` runs

Every stage goes through one runner. A chapter that raises is marked `error` and
retried next time; the run carries on. Full write-up, with source links and the
known problems: [docs/SYNC-AND-FETCH.md](docs/SYNC-AND-FETCH.md).

```mermaid
flowchart TD
    START(["webnovel-audio sync / render / fetch / parse"]) --> LOCK{"library pool<br/>(shared) free?"}
    LOCK -- "busy, no-wait" --> BUSY(["exit 2: locked event, pool + holder"])
    LOCK -- "busy" --> QUEUE["emit waiting, block until acquired"]
    QUEUE --> TARGETS
    LOCK -- "yes" --> TARGETS["targets = one series, or every enabled series"]
    TARGETS --> NEXTS{"another series?"}
    NEXTS -- "no" --> DRAIN["drain pending mastering jobs"]
    DRAIN --> BUNDLE["sync_bundle per touched series"]
    BUNDLE --> DONE(["emit done: ok / errors"])
    NEXTS -- "yes" --> BO{"provider is<br/>browser_only?"}
    BO -- "no" --> REFRESH["refresh chapter list over HTTP<br/>(if sync)"]
    BO -- "yes" --> HELD["todo = only chapters the browser already<br/>brought (raw file exists, or fetched/parsed);<br/>log how many still need grab"]
    REFRESH --> TODO["todo = outstanding(stage) or explicit range"]
    TODO --> CHAP
    HELD --> CHAP{"another chapter in todo?"}
    CHAP -- "no" --> NEXTS
    CHAP -- "yes" --> CLAIM{"declarative, and another run<br/>has it claimed or done?"}
    CLAIM -- "yes" --> SKIP["emit chapter skipped"]
    SKIP --> CHAP
    CLAIM -- "no" --> ADV["_advance(): fetch (net-provider pool) -> parse -><br/>render (synth pool), up to the requested stage"]
    ADV --> OK{"result"}
    OK -- "ok" --> MARK["mark_stage(rendered); emit chapter ok"]
    OK -- "raises Exception<br/>(incl. ContentError)" --> ERR["finish_err: status = error,<br/>error_stage = stage; retried next run"]
    OK -- "raises DependencyMissing<br/>(tagger, TTS, ffmpeg)" --> ESC["settle in-flight masters, emit abort,<br/>mark nothing, stop the run"]
    MARK --> CHAP
    ERR --> CHAP
    ESC --> DONE2(["caller sees the message"])
```

### How the browser fetch works (`grab`)

Royal Road is read through your own browser. `grab` runs a loopback server and
the extension asks it what to load next; the next chapter is released only
when the previous one has rendered.

```mermaid
sequenceDiagram
    autonumber
    participant UI as Control UI / CLI
    participant G as grab main thread<br/>(GrabLoop.run)
    participant S as grab HTTP thread<br/>(next_action / take_page)
    participant X as Extension<br/>(content.js, stateless)
    participant RR as royalroad.com
    participant DB as state.db

    UI->>G: grab --limit N
    G->>G: library pool (shared) + browser pool, build pending series list
    G->>S: start server (port, token)
    G->>X: open series URL + #wa=port:token
    Note over X: no storage: the run is the URL hash,<br/>put on every page the server sends us to
    X->>S: POST /page {html}
    S->>DB: ingest_raw -> _ingest_series_page (chapter list, reading position)
    S->>S: queue any chapter already fetched/parsed<br/>(left over from an earlier run)
    S-->>X: {ok}
    loop until the server says done
        X->>S: GET /next?wait=20
        Note over S: held open while the answer would be wait
        alt backlog not drained
            S-->>X: {action: wait, say: Waiting: rendering}
        else a new chapter is outstanding
            S-->>X: {action: fetch, url, say}
            X->>X: sleep 4-6 s (be polite)
            X->>RR: location.href = url + #wa=port:token
            RR-->>X: chapter page
            X->>S: POST /page {html}
            S->>DB: ingest_raw: mark_stage(fetched), write .raw
            S->>G: queue (series, number)
            S-->>X: {ok}
        else nothing left, or a stop
            S-->>X: {action: done, say, clean}
            X->>X: close tab if clean
        end
        G->>G: dequeue, run_stage(rendered, one chapter)
        G->>DB: mark_stage(rendered) or error
    end
    G->>UI: done: N ok, M error(s)
```

## Calling convention

Every pipeline verb takes the same two flags (there are no positional
arguments, so the order never matters):

```
webnovel-audio <verb> --target <target> [--range <range>]
```

**`--target`** is a tracked series (slug, id, or title substring) *or* a path /
URL for a one-off. The commands that only ever act on a tracked series (`series`,
`state`, `cast`, `lex`, `cache`, `sync`, `book`, `feed`, …) call the same thing
`--scope`; where it is optional, omitting it (or `@all`) means every enabled
series, and `lex` also accepts `@base` for the always-on lexicon.

**`--range`** is `N`, `N-M`, `N-`, `-M`, or a comma list (`1-3,7,20-25`), and its
presence changes the mood:

| | with a range | without |
|---|---|---|
| `render --target <s> --range 20-30` | **imperative** — render those, whatever their recorded state | **declarative** — render whatever is outstanding |
| `fetch --target <s> --range 20-30` | re-fetch those | fetch what's missing |
| `parse --target <s> --range 20-30` | re-parse those | parse what's unparsed |

So re-rendering after a config change is just `render --target <slug> --range 20-30`
— there's no separate "mark these dirty" step. (A chapter whose audio recipe is
unchanged is skipped even then; `render --force` overrides that.) Stages also pull
their own inputs: rendering chapters you never fetched will fetch and parse them
first.

## Commands

**Pipeline** — all take `--target <target> [--range R]`:

| command | what |
|---|---|
| `fetch --target T [--range R] [--limit N]` | download chapter source into the raw cache. For a series read through the browser (Royal Road), `fetch`, `parse` and `render` with `--range` open the browser for the selected chapters that have no saved page (`fetch` re-reads every selected page) and go on through the same grab loop, so one command does the selection whichever way its pages arrive |
| `parse --target T [--range R]` | raw → blocks → readable `.md`. `--explain` dumps the parse |
| `check --target T [--range R]` | cast / heteronyms / unknown names report. **Never writes** |
| `compounds [--scope S] [--range R] [--top N] [--all]` | closed compounds the TTS may mispronounce, across the whole library (or one series / range): words not in a dictionary that split into two common words, phonemized whole and as halves, flagged where they differ or where two sounds fuse at the join (`night`+`shade` → "ch"). **Never writes**; fix with `lex add` |
| `render --target T [--range R]` | → mastered `.opus`. `-o` for a one-off file, `--dry-run` for segments only. Reports how many segments came from cache. A chapter whose audio recipe (segments + audio settings) is unchanged is left alone; `--force` re-renders it anyway |
| `sync [--scope S] [--limit N]` | refresh + render everything outstanding; shows a size estimate and confirms first (`-y` to skip). Like `render`, `fetch`, `parse` and `grab`, it queues behind another job's use of the synthesizer or a site; `--no-wait` refuses instead (exit 2) |
| `tagger status` \| `install` \| `test` | the spaCy POS tagger the rules resolve against. **Required to render**, so it is a core dependency (small model included); `install --model en_core_web_md` (or `_lg`) upgrades |
| `progress [--scope S] [--watch [N]] [--recent]` | what a running sync is doing, from the live state DB, and who holds each resource pool. **Read-only**, safe mid-render |
| `stale [--scope S] [--range R] [--tags] [--why] [--json]` | what is out of date and why, with the command that fixes each: chapter `.md` text (missing, raw newer, front matter differs), audio (recomputed recipe ≠ `.recipe`: text/lexicon, cast/voice, `[audio]`, `[dsp]`, synth model…), Opus tags with `--tags` (ffprobe vs the DB), multi-chapter episodes. `--why` lists each chapter with the changed segments. **Read-only**; the whole library takes ~3 min |

**Series** (porcelain):

| command | what |
|---|---|
| `series add --url U [--from N] [--slug S] [--lead auto\|male\|female] [-n]` | start tracking — metadata only; `--from` marks 1..N `skipped`. The slug (the CLI name, folder and feed URL) is derived from the title; `--slug` sets it, `-n` reads the page and reports the title, chapter count, slug and voice set without tracking anything. `--lead` picks which default voice set is pinned: `male` is `[voices]`, `female` is `[voices.female_lead]` (the inversion); `auto` (default) reads the source's Female Lead / Male Lead tag |
| `series rename --scope S --slug NEW [--move] [-n]` | change the slug. The old one stays as an alias, so `--scope old` still works and `/feed/old.xml` redirects to the new URL; `--move` also renames the folder. Refused while any job (render, sync, grab, fetch, parse) runs |
| `series list` | dashboard: per-stage counts, what's next, errors |
| `series show --scope S` | one series in detail |
| `series enable\|disable --scope S` | include / exclude from `sync` — the UI calls this Pause/Resume |
| `series priority --scope S --priority N` | render order: higher goes first, 100 default. Orders `sync`, the CLI listing and the UI together. Separate from pause, so a paused series keeps its priority |
| `series refresh [--scope S]` | re-fetch chapter lists **and series metadata** (tags, rating, status) |
| `series forget --scope S [--purge]` | untrack (and drop everyone's saved places in it); `--purge` deletes the whole bundle — audio, text, raw and cache. `-n` lists what `--purge` would remove and the space freed |
| `series path --scope S` | print the bundle directory, bare — `cd "$(… series path x)"` |
| `series archive --scope S [-o F]` | tar the bundle; `--with-cache` to include `.cache/` |
| `series import --path DIR` \| `series scan [--root DIR]` | adopt a bundle / re-locate moved ones |
| `series export [--scope S]` | rewrite `manifest.toml` + `state.json` now |
| `series migrate [--scope S]` | move a pre-bundle series into the layout |
| `series reclaim` | drop shared-cache links now duplicated inside bundles |

**Web player people** — names picked in the player (no accounts):

| command | what |
|---|---|
| `profile list` | who has a place saved, in how many series, and when they last listened |
| `profile add NAME` | create a name ahead of time |
| `profile remove NAME [-y] [-n]` | delete a name and every place it saved. Asks first; `--json` does **not** imply consent; `-n` previews |

**Cache** — the synthesized-segment store (see [Segment cache](#segment-cache)):

| command | what |
|---|---|
| `cache status [--scope S]` | size, generations, per-series totals, what's reclaimable |
| `cache compact [--scope S]` | re-encode float32 wav → FLAC under the current generation |
| `cache prune [--scope S]` | delete unreachable entries; `--stale` drops old generations |
| `cache clear [--scope S]` | delete everything, reachable or not — quotes the CPU cost first |

`prune` and `clear` need explicit consent: `-y`, or "yes" at a terminal.
`--json` does **not** imply it. `-n` previews.

**State** (plumbing — the chapter state machine, by hand):

| command | what |
|---|---|
| `state show --scope S [--range R]` | per-chapter stage table |
| `state set --scope S --range R --status X` | `new` \| `fetched` \| `parsed` \| `rendered` \| `skipped` |
| `state reset --scope S [--range R]` | errors → `new`, to retry them |

**Lexicon / config / voices:**

| command | what |
|---|---|
| `cast edit --scope S` | open the series config (voices) in `$EDITOR` |
| `cast update --scope S [--range R]` | merge in speakers found in that range (`--diff` to preview) |
| `cast set --scope S --speaker NAME [--voice ID]` | assign one voice without an editor (`""` = unassigned) |
| `cast show --scope S` | the effective cast, including unassigned speakers |
| `lex edit --scope S` / `lex edit --scope @base` | open the per-series / always-on CSV in `$EDITOR` |
| `lex ignore --scope S --words W [W…]` | mark words "reads fine", so `check` stops listing them |
| `lex add --scope S --surface W --respell R` | append a row without opening an editor (`--pos` to scope it, `--note` to say why, `--scope @base` to write the always-on file) |
| `lex promote --scope S --surface W [--pos P]` | move a row from the series file into the always-on base, once it turns out not to be series-specific |
| `lex list [--scope S]` | show effective entries (base + series, merged) |
| `config show` / `config edit` | resolved paths / open `config.toml` |
| `pron TEXT [--scope S]` | how the TTS will say it: phonemes + a rough gloss |
| `voices list` / `voices demo` | the 28 ids / a chaptered audition file |

**Delivery + misc:** `serve [--host H] [--port N]`, `feed [--scope S]`,
`episodes [--scope S]` (join `[feed] chapters_per_episode` chapters into one
feed episode; sync does this after rendering),
`book --scope S [--range R] [-o FILE]`, `retag [--scope S]` (refresh Opus tags
with no re-encode), `schema` (the command surface as JSON), `models fetch|path`,
`grab [--scope S] [--range R] [--upto fetched|parsed|rendered]` (fetch through
the browser extension; `--range` needs `--scope`), `ingest`, `ui`.

**Running the server as a service** (a systemd *user* unit, `webnovel-audio.service`):

| command | what |
|---|---|
| `service install [-n]` | write the unit (runs `serve` from the config file's directory) and reload systemd; does not start it. `-n` prints the unit instead |
| `service enable [--no-start]` | start it now and at every login. Refuses if something else already holds the port (stop a hand-started `serve` first) |
| `service disable` | stop it and stop it starting at login; the unit file stays |
| `service restart` | restart it, e.g. after updating the code |
| `service status` | installed, enabled, running, pid, the URL and, when it is down, the last log lines |
| `service remove [-n]` | stop, disable and delete the unit. Safe when nothing is installed |

It restarts itself if it crashes. It starts at login, not at boot, unless you run
`loginctl enable-linger $USER`; `service status` says which. Logs: `journalctl --user -u webnovel-audio`.

### Driving it from a script or an agent

`schema` emits every command, argument and choice, walked out of argparse
so it can't drift from the real parser — enough to plan against without reading
`--help`. Failures under `--json` are structured rather than prose:

```json
{"ok": false, "error": {"code": "no_such_series",
                        "message": "no tracked series matching 'skypride'",
                        "hint": "webnovel-audio series list"}}
```

so a caller branches on `code` instead of matching English. Exit codes are `0`
ok, `1` failed, `2` refused because another job holds a resource pool (see
[Running jobs side by side](#running-jobs-side-by-side)). Everything that changes
state has a non-interactive form — `cast set`, `lex add`, `lex ignore`,
`state set`, `series enable|disable` — and `sync --estimate --json` reports the
cost before committing to it.

### Volumes

Royal Road serials often restart chapter numbering per volume, each with its own
cover — Sky Pride has six. `window.volumes` gives an authoritative mapping and
every chapter carries its `volumeId`, so this is modelled as an **attribute of
the chapter**, not as separate series: one cast, one lexicon, one config, with
volume driving display and delivery.

- the chapter pane gains a **Vol** column (hidden for series without volumes)
- the feed emits `<itunes:season>` per volume and a volume-relative
  `<itunes:episode>`, so a chapter reads as "Volume 2, episode 16" instead of
  "chapter 69"
- each volume's cover is cached alongside the series cover
- Opus tags carry `VOLUME`, `VOLUME_INDEX`, a volume-relative `TRACKNUMBER`,
  and an `album` of `<series> — <volume>`

Two things the data forces: **a chapter in no volume is normal** (authors assign
them per chapter — Spector leaves 529 of 746 unassigned), and the position
within a volume is *not* the author's chapter number, because an interstitial
shifts it. Show notes therefore name the volume but never assert a chapter
number that would contradict the title.

`--json` is available on `series`, `state`, `check`, `config`, and the pipeline
verbs; `sync`/`fetch`/`render` stream one JSON event per line. Bare
`webnovel-audio` prints help — it never launches the UI implicitly; use
`webnovel-audio ui` for that.

### Running jobs side by side

Jobs against one library queue for the resources they share rather than
refusing each other, so `render --range 196` while a `grab` runs waits its turn
for the synthesizer and then renders. The resources are named pools, each an
`flock` beside the state DB (released if its holder dies):

| pool | taken by | for |
|---|---|---|
| `library` | every job, shared; `cache prune`/`clear` and `series rename` exclusively | the whole command |
| `browser` | `grab` | the whole run |
| `synth` | rendering | one chapter's synthesis (not its mastering) |
| `net-<provider>` | fetching | one page |

They are always taken in that order (library, browser, synth, net), which rules
out deadlock. A job that has to wait prints `waiting for synth (held by …, pid
N, since 14:02)`, or under `--json` emits a `waiting` event and then an
`acquired` one; the control UI shows it in the status line. `--no-wait` on
`render`, `fetch`, `parse`, `sync` and `grab` refuses instead, with exit 2 and a
`locked` event naming the pool and its holder. `cache prune`/`clear` wait only
at a terminal, and `series rename` always refuses while a job runs. Two `sync`s
over the same series share the work: each skips chapters the other has claimed
or finished. `webnovel-audio progress` shows who holds each pool. Details:
[docs/SYNC-AND-FETCH.md](docs/SYNC-AND-FETCH.md#4-resource-pools).

### Command-line examples

```sh
# start tracking; --from 40 means "I've already read 40, skip them"
webnovel-audio series add --url https://www.royalroad.com/fiction/12345/some-fiction --from 40

# what's tracked, where each one is
webnovel-audio series list
webnovel-audio state show --scope some-fiction --range 1-20      # per-chapter detail

# the cheap stages, ahead of time
webnovel-audio fetch --target some-fiction --range 41-50
webnovel-audio parse --target some-fiction --range 41-50
webnovel-audio check --target some-fiction --range 41-50  # report: what needs deciding
webnovel-audio cast update --scope some-fiction --range 41-50  # add the speakers it found

# tune, then render
webnovel-audio cast edit --scope some-fiction      # adjust voices by ear
webnovel-audio lex edit --scope some-fiction       # pronunciations
webnovel-audio render --target some-fiction --range 41-50

# heard a problem in 44-46? fix, then just render them again
webnovel-audio lex add --scope some-fiction --surface Kaelith --respell kay-lith
webnovel-audio render --target some-fiction --range 44-46

# the steady state
webnovel-audio sync                              # everything new, everywhere
webnovel-audio sync --scope some-fiction --limit 3

# one-off file or URL, no tracking involved
webnovel-audio check --target ./some-chapter.html
webnovel-audio render --target ./some-chapter.html -o out.opus

# hear how a name will be said before committing to a respelling
webnovel-audio pron Kaelith --scope some-fiction
webnovel-audio voices demo -o voices.opus

# delivery
webnovel-audio serve
webnovel-audio book --scope some-fiction --range 1-40 -o some-fiction.m4b

# done with a series? stop syncing it
webnovel-audio series disable --scope some-fiction

# script against it
webnovel-audio series list --json | jq '.series[] | {slug, pending}'
```

### Control UI

```sh
uv run webnovel-audio ui                      # picks a usable interpreter
uv run webnovel-audio ui --interpreter /usr/bin/python3     # or name one
```

A Tcl/Tk front end laid out like **gitk** ([screenshot](#from-the-control-ui)).

`webnovel-audio ui` launches it; `~/.local/bin/wn-ui` is a one-word wrapper
that works from any directory.

The UI is hosted by `ui/host.py`, which imports `tkinter` and nothing else —
it talks to the CLI over `--json` for everything it shows. That is why it can
run under a *different* interpreter than the one this package is installed
in, and why it goes looking for one: a Tk compiled without Xft sees a single
font family and draws chapter text in the X11 `fixed` bitmap font. Curly
quotes, em dashes and ellipses then render at zero width — absent from the
line with nothing marking the gap — and every size and weight request
collapses to one face, so there is no bold and no headings either. Every
uv-managed interpreter has such a Tk, so `ui` prefers its own and quietly
reroutes to the system Python when its own cannot render. It says so when it
does.

`--interpreter` forces a specific one. That is the way to run the UI on
Tk 9, whose ttk reads the X resource database natively — worth trying, not
worth adopting while the only Tk 9 here is the Xft-less one:

```sh
webnovel-audio ui --interpreter ~/.local/share/uv/python/cpython-3.14.7-linux-x86_64-gnu/bin/python3.14
```

The UI has no themes. It reads the X resource database, which Tk loads from
the root window at startup on its own — even under Wayland, via XWayland — and
which Omarchy fills with the live desktop palette on every `omarchy theme set`.
So on a Tk 9 interpreter the window is already the same colours as the terminal
it was launched from before any of this project's code runs. **Theme** in the
toolbar offers **System**, **Light** and **Dark**: the latter two load a
checked-in resource fragment (`ui/theme`, Catppuccin Mocha/Latte) at a priority
that outranks the root window, so they override the desktop rather than
replacing a theme. **Reload colours** re-reads whichever fragment is current,
which is how an `omarchy theme set` made after the UI started gets picked up —
X resources are read once at startup and there is no change signal.

The ttk side is `clamx` (`ui/vendor`, vendored from
[`tk-omarchy-theme`](https://github.com/jrobrien/tk-omarchy-theme)): clam's
geometry with its palette read from those same resources. It is what makes the
three modes work at all — ttk reads the database once at startup on *every* Tk
version, so an override loaded later is invisible to it until
`ttk::theme::clamx::refresh` asks again.

Off Omarchy the same path still works: the standard resource names are Tk's
own, so anything that populates them (a plain `.Xresources` and `xrdb`) themes
the UI, and on a machine that publishes nothing at all the dark fragment is
installed as a floor — below the root window's own entries, so it only decides
what nobody else has an opinion about. The four chapter-stage colours come from
the `*omarchy*` hue extension; a theme is free to collapse two of them onto one
colour, which is why the Stage column's text, not its colour, is what carries
the meaning.

**View** in the toolbar also carries the text size: `Ctrl +` and `Ctrl -` step
it, `Ctrl 0` goes back to the desktop's own sizes, and the level is remembered
in `ui.conf` across restarts. It moves the whole window — panes, trees, menus
and headings together — because every font here is one of Tk's named fonts,
and a step refuses rather than clamps once anything would land below 6pt or
above 42pt.

Selecting a series scrolls the chapter list to the first chapter still to be
done, a couple of rendered rows below the top — a long series is hundreds of
finished rows followed by the few that matter, and the list otherwise opens on
ancient history. `skipped` doesn't count as outstanding, and a series with
nothing left to do is left where it is.

Beyond running a stage over the selection, the right-click menu marks chapters
skipped/new and clears errors; shift/ctrl select ranges and scattered picks.
Playback uses `$WEBNOVEL_AUDIO_PLAYER` (e.g. `mpv --no-video`) if set, else
`xdg-open`. The selection becomes one comma range —
picking 1, 2, 3, 7, 20, 21 runs `render --target <slug> --range 1-3,7,20-21`.

Right-click a series to pause/resume it or **set its priority** — one number
that orders `sync`, this list and the CLI together, so what renders first and
what is at the top of the window cannot disagree. Higher goes first (100 is
the default; leave gaps so you can insert between). Pausing is a separate
axis: a paused series sinks to the bottom but keeps its priority, and gets it
back on resume.

**Sync…** in the toolbar covers every series; right-click a series for **Sync…**
on just that one. Either shows a live CPU estimate before it starts, and while a
command runs the chapter and series lists update as each chapter finishes.
**Add series…** reads the series page first and shows the title and the slug it
would be tracked under, editable, with a warning if it is taken; nothing is tracked until
you press **Add**. Right-click a series → **Rename…** changes it later (the old name keeps
working for podcast subscriptions). **Open source page** opens the series on its site, in your
browser, for following, rating or reviewing it there. **Delete series…** lists what would be removed and the
disk space it frees, then asks *Really delete <slug>?* before touching anything. The Cast and Lexicon tabs
edit the bundle's `config.toml` and `lexicon.csv` in place, with an
mtime check so a file that `cast update` changed underneath is never silently
clobbered; **Open in $EDITOR** hands off to `$WEBNOVEL_AUDIO_EDITOR` / `$VISUAL`
/ `$EDITOR` when you want real editing, always in a **new window**. The UI has
no controlling terminal, so a TUI editor exec'd straight from it silently does
nothing: a bare `EDITOR=nvim` is wrapped in `xdg-terminal-exec`, and a leading
`--inline` is dropped — that flag means "use the terminal you already have",
which is how Omarchy's `omarchy-launch-editor` decides between running in
place and opening a window. A GUI editor is launched as given.

The toolbar's **Service…** opens a dialog for the web server's systemd user service: its
state (running, pid, URL, whether it starts at login), then only the actions that make sense
(install and start, enable, restart, disable, remove, open the player, show the log), with a
confirmation before restart, disable or remove. If another process holds the port it says
which. Window/sash geometry persists.

The **Markdown** tab shows the selected chapter's `.md` — read-only, wrapped,
and with the filename on the tab. It needs exactly one chapter selected, and
when there is no `.md` yet it says which stage is missing rather than going
blank. All three tabs get shallow syntax highlighting; `$EDITOR` is a button
away and does it properly.

`ui` runs the UI under `ui/host.py` and exports `WEBNOVEL_AUDIO` so it finds
the CLI. `python ui/host.py ui/control.tcl` works directly too — set
`WEBNOVEL_AUDIO=/path/to/webnovel-audio` if it isn't found. `wish
ui/control.tcl` still runs, and is occasionally handy for a Tcl-level problem,
but tkinter is the supported and tested host.

### Adding a content source

Royal Road, ScribbleHub and local `.html` are **providers**
(`src/webnovel_audio/providers/`); plain `.txt` is passed through as-is. A new
site is one `Provider` subclass in its own module that produces a
`document.Document`; everything downstream — audio, the readable `.md`, the
feed, `.m4b` — is provider-agnostic, and a test keeps site knowledge out of it.
Contract: [`docs/PROVIDERS.md`](docs/PROVIDERS.md).

Per-series overrides live in the bundle: `library/<slug>/config.toml` takes any
`config.toml` section and is merged over the base config for that series.

## How it works

### Where a series lives

Everything about one series is **one directory** — its *bundle*. Move it, tar it,
park it on a slow disk, or `rm -rf` it; nothing else needs updating.

```
library/sky-pride/                  ← the bundle (relocatable)
├── manifest.toml         identity + provenance      machine-written
├── state.json            per-chapter state export   machine-written
├── config.toml           voices, cast, DSP          hand-edited
├── lexicon.csv           pronunciations             hand-edited
├── chapters/
│   ├── 069-….md              readable story text
│   ├── 069-….opus            mastered mono Opus, −19 LUFS, tagged
│   └── 069-….segments.json   the narration script (voice/style/pause per line)
├── covers/
│   ├── cover.jpg
│   └── cover-v10397.jpg      per-volume art, when the fiction has volumes
├── .raw/<id>.html        the fetched page (provenance; re-fetched if deleted)
└── .cache/<backend>/<fingerprint>/<sha1>.flac      synthesized segments
```

The three hand-edited/machine-written files are split by **who writes them**:
`config.toml` and `lexicon.csv` are yours (and `cast set` / `lex add` rewrite
them in place, preserving comments); `manifest.toml` and `state.json` are
rewritten on every sync, so hand edits there are lost.

| file | |
|---|---|
| `chapters/NNN-….md` | readable story text — decoys removed, structure recovered (`#` / `* * *` / `> ` / `[Handle: …]`), italics → `*…*`, **before** spoken-form rewriting; YAML front-matter with `source`, IDs, fetch time, a SHA-256 of the raw HTML |
| `manifest.toml` | uuid, provider + source URL, and hashes of the base lexicon/config it was rendered against |
| `state.json` | every chapter row, paths bundle-relative — this is what makes `series import` exact, including render timings a file scan could never recover |

`pandoc library/<slug>/chapters/*.md -o book.epub` works today.

**Not in the bundle**, deliberately:

| | |
|---|---|
| `~/.local/state/webnovel-audio/state.db` | the operational index across all series. Rebuildable: `series scan` replays every bundle's `state.json` into a fresh one |
| `config.toml` | base config, in the working directory (`-c` for another) |
| `data/lexicons/_base.csv` | always-on rules — names and heteronyms — applied under every series |
| `~/.cache/webnovel-audio/` | the Kokoro model + voice weights (~400 MB, shared) |

### Moving, archiving, deleting

```sh
webnovel-audio series path --scope sky-pride                # where is it?
mv library/sky-pride /mnt/big/ && webnovel-audio series scan --root /mnt/big
webnovel-audio series archive --scope sky-pride -o sp.tar.zst   # cache excluded
webnovel-audio series forget --scope sky-pride --purge      # bundle and all
```

A bundle that has gone missing is a **supported state**, not an error —
`rm -rf` on a series directory is a legitimate way to reclaim space in a hurry.
`series list` marks it, `series scan` reports it, and nothing infers a deletion
from absence: an unplugged drive must never look like a decision. Restoring is
`tar xf` plus `series scan`.

### Segment cache

Every synthesized segment is cached under
`.cache/<backend>/<fingerprint>/<sha1>.flac`, keyed on
`text|voice|style|rate|pitch|sample_rate` — post-lexicon, so a pronunciation fix
invalidates exactly the lines that changed and nothing else. Re-rendering 38
chapters after one lexicon edit re-synthesized 31 of 7,850 segments and ran
**7.8× faster** than the original pass.

`<fingerprint>` is a short hash of the model bytes, the voice embeddings, the
language, and the g2p chain (espeak-ng / phonemizer / kokoro-onnx versions). It
exists because those change the audio *without* changing the cache key — an
`espeakng-loader` bump can re-phonemize the whole library with no model change
and no visible signal. A bump starts a new generation instead of silently
reusing the old model's audio; `chapters.synth_fingerprint` and the
`SYNTH_MODEL` Opus tag record which generation made each file, and
`cache status` warns when one series spans two.

Segments are FLAC/PCM_16 — about 29% of the float32 they replaced, with a
−96 dBFS error floor far below what the ~48 kbps Opus encode contributes.

### Internal monologue

HTML ingest keeps italic character ranges. A sentence that is ≥
`synth.thought_threshold` (0.6) italic is routed to `voices.thought` and gets the
`[dsp.thought]` chain. Partial-paragraph italics split correctly — "He grimaced.
*Worth a shot.*" → one narration sentence + one thought sentence.

### Casting

`check --target <target>` runs the attributor and prints `character → Kokoro voice id`
with line counts and a gender guess; paste into `config.toml`, adjust. Speakers
referred to only descriptively ("the old woman") become a lowercase key
(`woman`) you map like any other. `[cast] protagonist` catches untagged
first-person lines; unmapped speakers use `[cast] default`. Attribution is
rules-only and deterministic — it gets tags, pronoun tags, volleys and untagged
continuations right, and mis-assigns the occasional oddly-phrased line, which you
fix in the cast map.

`series add` writes the bundle's `config.toml` immediately, pinning the
**resolved** voices — narrator, thought, dialogue default, system, chat pool.
That's deliberate: global defaults get retuned as you start new series, and
without a pin, re-rendering chapter 12 of an old one would come out in a
different voice than 11 and 13. Same reasoning as a lockfile. (Timing and DSP
are *not* pinned — those are global taste, and a change there is one you want
everywhere.)

Which voices get pinned depends on the series' lead. `[voices]` is the male-lead
set; `[voices.female_lead]` is its inversion (male narrator and thoughts, female
dialogue default). `series add` reads the source's `Female Lead` / `Male Lead` tag
to choose (no tag, or both, means the male set), `--lead male|female` overrides it,
and the UI's Add dialog shows the choice after Look up. The system robot voice is
shared by both. After adding, the pinned `config.toml` is the series' own and is
edited like any other.

`cast update --scope <slug> [--range R]` then samples the range and appends a
`[cast.voices]` entry per speaker it hasn't seen, commented with line count and
gender — `"Mara" = "af_heart"   # 48 line(s), female`. Run it again on a later
range once new characters appear; it **only ever adds**, never rewrites what
you've tuned. `--diff` shows what it would add.

A speaker whose gender it can't infer — descriptive referents (`girl`, `man`)
and honorifics — is written **unassigned**: `"girl" = ""   # 15 line(s), gender
unclear — pick one`. It stays visible in the file to fix, and falls back to
`[cast] default` until you do. A wrong guess reads like a decision somebody
made; an empty value reads as unfinished.

`check` reports two other things over the same text, and writes nothing:

- **Heteronyms** — `tear`, `bow`, `wind`, `lead` … flagged with surrounding
  context. These are never auto-corrected: the right reading changes from
  sentence to sentence, so there's no safe blanket fix. Judge by ear, and if one
  matters, a **multi-word lexicon entry** (`a tear in,a tair in`) pins just that
  phrase.
- **Unknown proper nouns** — names in no lexicon yet, most frequent first
  (`--top N`). Fix one with `lex add --scope <slug> --surface <word> --respell <spelling>`; silence one you've
  checked with `lex ignore --scope <slug> --words <word>…`, which records it as "reads fine" so
  the list shrinks toward zero. Bulk-dumping candidates into the CSV was worse
  than nothing — a spell-checker's allowlist, not a to-do list.

To pick voice ids by ear, `webnovel-audio voices demo -o voices.opus` renders
one file that says each id then reads a sample paragraph in it (`--only a,b,c`
for a shortlist, `--pause MS` for the gap). It's chaptered one-per-voice — in mpv
jump with PgUp/PgDn (the voice id shows on the OSD), or `mpv --start='#5' …`.

### Livestream chat

`[Handle (Location): message]` lines (a livestream chat watching the protagonist)
become a `chat` style: each handle → a voice from `[chat.voices]` (first distinct
handles get distinct voices so an exchange never collides), the whole layer
band-limited via `[dsp.chat]` and read a bit faster, a soft earcon before each
run, the handle spoken once per chapter. Bracketed lines with **no** `Handle:`
head (`[Scan complete…]`) stay `system` — the in-fiction AI.

### Delivery

`serve` runs a `http.server` (localhost/LAN) with one process and one port:

- `/` is the **web player** (`/player/` is an alias), backed by a small JSON api
  under `/api/` — `library`, `profiles` and `positions`. Its only writes are
  creating a name and saving a place; both take `application/json` only and the
  server sends no CORS headers, so another website cannot write through a
  visitor's browser.
- `/feed/<slug>.xml` is a live RSS 2.0 + iTunes feed (a renamed series's old URL answers 301 to the new one); `/audio/…` and `/cover/…`
  serve files with single-range support.
- A series with short chapters can list several chapters per episode: set
  `[feed] chapters_per_episode = 5` in its `config.toml`. The chapters are
  joined without re-encoding into `<bundle>/episodes/`, with a chapter mark
  per chapter (AntennaPod shows them). Groups are a fixed count so an episode's
  GUID never changes, restart at each volume, and only a leading run of fully
  rendered groups is published; the short last one waits
  `partial_after_days` (7). Rendering, fixes and `--range` stay per chapter. Opus-in-Ogg works in AntennaPod /
  Podcast Addict / gPodder; Apple Podcasts and Overcast don't — use `book` for
  a `.m4b`.
- Episode order: each item's `pubDate` is the chapter's publish date, pulled
  back where needed so dates strictly increase in chapter order (a second
  apart when the source gives several chapters one time, or out of order), so
  a player sorting by date plays chapters in order.
- `[feed] number_titles` (base default `"auto"`): put the library number in
  front of an episode title that has no number of its own
  (`039 · Viola Windtänzer`, `039–043 · …` for a joined episode); `"always"`
  numbers every title, `"never"` none. The Opus `title` tag follows it, so
  after changing it run `retag --scope S`.

The server and a running render share one SQLite state DB. Reads never wait
(WAL); a position save waits at most two seconds for the renderer's write lock,
then answers `503` with `Retry-After` and the page retries.

Everything is read-only for the library and unauthenticated, so keep it on the
LAN or a tailnet. `[serve] access_log` writes one line per request (client,
path, status, bytes, redirect target) to a rotating file of about 4 MB; audio and
cover fetches are collapsed to one line per client per file per ten minutes.

**Tailscale.** Set `tailnet_url` to this machine's tailnet address and the web
player is reachable away from home; feed and enclosure URLs follow whichever
address the client used. To move a podcast app's existing subscriptions onto the
tailnet address, turn on `redirect_to_tailnet` for one refresh: every feed asked
for on any other host answers `301`, which AntennaPod follows and remembers.
Turn it off again afterwards.

## Configuration

`config.toml` (copy from `config.example.toml`, auto-detected in the working
directory; `-c` for a different one):

`[general]` `base_lexicon` (always-on) + cache/model paths · `[voices]` fallback voices · `[cast]` + `[cast.voices]`
per-series casting (`seed_chapters` = `check`'s default sample window) · `[chat]` livestream-chat behaviour · `[synth]`
(`thought_threshold`, `system_rate`) · `[pauses]` · `[audio]` loudness, `mastering` (`fast` | `loudnorm`), `master_jobs` ·
`[dsp.*]` effect chains keyed by speaker / voice / style · `[library]`
(`library_dir`, `state_db`) · one table per provider (`[royalroad]`,
`[scribblehub]`: `request_delay`) · `[serve]` (`host`, `port`, `base_url`, `tailnet_url`, `redirect_to_tailnet`, `access_log`) ·
`[book]` bitrate.

## Development

```sh
uv run pytest -q            # ~330 tests, fully offline (the web player's JS tests run if `node` is installed)
uv run python -m compileall -q src/
```

The UI tests build real Tk windows, so they run on a **private X display**
(`xctl start`, headless Xvfb) rather than on the desktop — otherwise every
probe's window maps on the real screen, and under a tiling compositor it
tiles, takes focus and reflows whatever you were doing for as long as the
suite runs. The display is claimed at import and torn down at exit; with no
`xctl` on PATH they fall back to the real display.

That display is also loaded with `tests/ui/fake-desktop.Xresources`, a
palette deliberately unlike both checked-in fragments, and
`WEBNOVEL_AUDIO_XRESOURCES` points "system" mode at the same file — so the
theme tests assert against a known desktop instead of whatever the machine's
Omarchy theme happens to be. To watch them run, start a visible session and
point the suite at it:

```sh
disp=$(xctl start -w -x tests/ui/fake-desktop.Xresources)
WEBNOVEL_AUDIO_TEST_DISPLAY=$disp uv run pytest tests/test_ui.py -q
xctl stop "$disp"
```

Regenerating `docs/img/ui.png` (Hyprland): put the geometry in `ui.conf` —
`control.tcl` applies it late, so a `wm geometry` set before sourcing is
overwritten — then let the compositor hand the window that size by floating
it, and capture without touching the geometry afterwards:

```sh
cp ~/.config/webnovel-audio/ui.conf{,.bak}
printf 'main 1600x950+24+60\ntopheight 150\nbotwidth 690\nlimit 10\ntheme system\nfontzoom 0\n' \
    > ~/.config/webnovel-audio/ui.conf
WEBNOVEL_AUDIO=$PWD/.venv/bin/webnovel-audio python ui/host.py ui/control.tcl &
PID=$!
sleep 8
A=$(hyprctl clients -j | jq -r --argjson p "$PID" '.[]|select(.pid==$p)|.address')
hyprctl repl "local w = hl.get_window('address:$A')
  hl.dispatch(hl.dsp.window.float(w))
  hl.dispatch(hl.dsp.window.set_prop(w, 'opaque', true))"
sleep 2
read X Y W H < <(hyprctl clients -j | jq -r --arg a "$A" '.[]|select(.address==$a)|"\(.at[0]) \(.at[1]) \(.size[0]) \(.size[1])"')
grim -g "$X,$Y ${W}x${H}" docs/img/ui.png
kill -9 $PID                                  # -9, so it cannot save_conf over the backup
mv ~/.config/webnovel-audio/ui.conf{.bak,}
```

Five traps, all of which have bitten:

- **`hyprctl dispatch`/`keyword` no longer take a string.** Hyprland 0.56.2
  parses the argument as Lua, so the old `hyprctl dispatch setfloating
  address:0x…` fails with *"')' expected near 'address'"*. Everything goes
  through `hyprctl repl` and the `hl.*` API now: `hl.get_window(selector)`
  for the handle, `hl.dispatch(hl.dsp.window.<verb>(w, …))` for the action.
  `hyprctl repl 'return table.concat(...)'` over `pairs(hl.dsp.window)` is
  how to find the verbs; there is no per-function help.
- **Float rather than resize.** Under a tiling layout the window maps at its
  tile size, not the one `ui.conf` asked for. Floating it makes Hyprland give
  it back its *requested* size, so the geometry arrives without an explicit
  resize — which matters because resizing after the map leaves stale
  framebuffer where Tk doesn't repaint, and other windows bleed through the
  empty parts of a pane. Match on `.pid`, not `.title`: another copy of the
  UI may already be running, and both answer to `webnovel-audio`.
- Omarchy's default opacity rule makes the dark panes translucent, which
  `grim` captures faithfully. `set_prop(w, 'opaque', true)` is the fix.
- **`grim -g` captures a screen region, not a window.** A window on a
  workspace that is not currently displayed has coordinates in `hyprctl
  clients`, and cropping to them silently captures whatever *is* on screen
  there — a terminal, in the case that caught this. Check
  `.workspace.id` against `hyprctl activeworkspace` before trusting the
  crop, and look at the PNG afterwards. Capturing an already-open window is
  otherwise fine, and avoids the launch dance entirely.
- Let the event loop run while waiting. A blocking Tcl `after` stops redraws,
  and `grim` then captures a half-painted frame.

To float it at an exact size without a compositor rule, set the X11 window
type before it maps: `wm attributes . -type dialog`.

Layout: `providers` (source → `ingest` Document) → `normalize` / `dialogue` /
`segment` (blocks → narration script) → `synth/` (Kokoro or a silent `null`
backend) → `audio` (master + Opus) ; `textout` (Document → Markdown) ; `royalroad`
+ `db` + `sync` (library) ; `feed` + `serve` + `package` (delivery). `cli` wires
it together; `ui/` is a Tcl/Tk front end over the CLI.

## Status & scope

Personal project, still moving. It scrapes Royal Road for **personal listening
only** — respect authors who sell their own audiobooks, and the site's terms.
No warranty.

## License

[0BSD](LICENSE) (BSD Zero Clause) — do anything, no attribution or notice
required. (Swap in the Unlicense or CC0 if you prefer the public-domain framing;
0BSD is the same permissiveness with fewer jurisdictional questions.)

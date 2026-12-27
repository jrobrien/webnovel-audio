# Plan: one fetch action, whatever the transport

Status: **done** (2026-11-28); see [As built](#as-built).

## Problem

A series whose provider is `browser_only` (Royal Road) has two ways in, and the
UI exposes both as unrelated actions:

- chapter right-click **Fetch** / **Render** run `fetch|render --target S
  --range R`. For a chapter with no saved page, `_do_fetch` calls
  `prov.fetch`, which raises `BrowserOnly`; `run_stage.finish_err` records it as
  a chapter **error** that the user then clears by hand.
- series right-click **Fetch in browser…** and **Sync…** run `grab`, which only
  takes a series and a limit, always walks `status='new'` chapters in order, and
  always renders.

So there's no way to say "fetch (or render) exactly these chapters" for a
browser series, and asking for it corrupts their state.

Also, re-rendering a whole series from the UI needs a click and a shift-click
across the chapter list (no select-all) and right-click Render.

## Design

### 1. `grab` takes a range and a stop stage

`grab [--scope S] [--range R] [--upto fetched|parsed|rendered]` (default
`rendered`, today's behaviour).

- `--range` needs `--scope` (a range is per series). The loop's chapter picker
  (`GrabLoop.next_action`, today `status='new' ORDER BY ord`) becomes: chapters
  in the range whose page is not held (`raw_path` missing or file gone), in
  order, whatever their status (`new`, or `error` with no page). Chapters in the
  range that already have a page are queued straight for the stop stage
  without visiting the browser.
- `--limit` keeps meaning "per series this run".
- `--upto fetched`: the page is saved and the chapter marked `fetched`; nothing
  is queued for render. `parsed`: parse runs (cheap, on the calling thread).
  `rendered`: as now.
- Work left from an earlier run (`take_page`'s series-page branch, which queues
  `fetched`/`parsed`/page-held `error` chapters) is limited to the range when one
  is given.

### 2. `fetch`/`parse`/`render --range` route browser series through grab

In `cli` (the stage verbs), when the target is a tracked series whose provider is
`browser_only` and any chapter in the range has no saved page (and the stage
needs one): run the grab loop for that series with that range and `--upto`
the requested stage instead of `run_stage`. Same `--json` event stream (grab
already emits the `run_stage` event shapes), same exit codes, same pools
(grab takes library shared + browser + synth per chapter). Chapters that do
have pages are handled by the same loop, so one command covers a mixed
selection.

Text output says so once: `N chapter(s) need the browser: opening it`.

### 3. A refusal is not a chapter error

Independently of 2 (belt and braces, and for other callers of `run_stage`):
`BrowserOnly` raised while fetching a chapter is not recorded with
`db.mark(..., "error")`. `run_stage` emits a `chapter` event with
`result: "needs-browser"`, leaves the row as it was, counts it in a new
`res.needs_browser`, and logs one summary line with the grab command to run.

### 4. UI

- Chapter right-click **Fetch** / **Parse** / **Render**: unchanged commands;
  they now just work for browser series (2). `run_cmd` already streams grab's
  events.
- Series right-click: remove **Fetch in browser…** (Sync… already picks grab
  for a browser series). Add **Re-render series…**: confirms ("re-render N
  rendered chapters of S? chapters whose audio recipe is unchanged are
  skipped"), then `render --target S --range <every rendered chapter>`.
- Chapter list: Ctrl-A (and Cmd-A on mac bindings if present) selects every
  chapter row.
- `dlg_grab` stays as the implementation Sync… uses; only its menu entry goes.

## Tests

- grab picker with a range: only range chapters, page-less first in order;
  page-held ones queued without a browser visit (fake render, fake browser
  through the existing grab test harness).
- `--upto fetched` never renders; `--upto parsed` parses, never renders.
- `--range` without `--scope` is a usage error.
- `fetch --target <rr series> --range R` with no pages runs the grab path (patch
  GrabLoop to a recorder) and never marks an error; with every page held it
  runs `run_stage` as before.
- `run_stage` with a provider raising `BrowserOnly`: chapter status unchanged,
  `needs-browser` event, `res.needs_browser` counted.
- UI probe (private display): series menu has Re-render series… and no
  Fetch in browser…; Ctrl-A selects all rows.

## Docs

README command table (`grab --range/--upto`, stage verbs on browser series),
SYNC-AND-FETCH.md (one fetch action), the webnovel-audio skill if it mentions
"Fetch in browser".

## As built

- `sync.needs_browser(cfg, db, series, stage, spans)` decides the routing;
  `sync.held_page` is "page held" (the DB's `raw_path`, or the file where a fetch
  would put it). `compact_range` moved from `stale` to `sync`.
- An explicit `fetch --range` on a browser series re-reads **every** selected
  page, held or not, as `fetch` does over HTTP (`GrabLoop.refetch`,
  `ingest_raw(force=True)`); `parse`/`render` visit the browser only for missing
  pages.
- `skipped` chapters are never sent for, so Ctrl-A + Render over a series with a
  hiatus notice does not open the browser for it.
- `--upto fetched` emits a `chapter` event per page filed, so the UI's row
  updates live; `done` counts pages filed.
- `ingest_raw`'s chapter result also carries `title` and `was`.
- The chapter menu needed no change: its Fetch/Parse/Render run the same
  commands, which now route.

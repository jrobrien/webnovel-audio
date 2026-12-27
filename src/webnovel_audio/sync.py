"""Track web serials and batch-render new chapters into a library.

Site-agnostic: every source-specific step goes through the series' provider
(`providers.get(series["provider"])`).
"""
from __future__ import annotations

import contextlib
import copy
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor
from concurrent.futures import wait as _futures_wait
from dataclasses import dataclass
import os
import json
import re
import subprocess
import time
import tomllib
from dataclasses import dataclass

from . import bundle, pipeline, pools, providers
from .config import Config
from .db import DB
from .document import stamp_provenance
from .errors import DependencyMissing
from .normalize import short_title
from .providers import ChapterRef
from .safepath import safe_slug


def _db(cfg: Config) -> DB:
    return DB(cfg.library.state_db)


#: a busy pool, raised by `pools.hold(..., wait=False)`. The old name for the one
#: lock there used to be; `except SyncLocked` catches a busy pool of any name.
SyncLocked = pools.PoolBusy


def _lock_path(cfg: Config) -> str:
    """The `library` pool's file (`sync.lock`, the name it always had)."""
    return pools.lock_path(cfg, pools.LIBRARY)


def sync_lock(cfg: Config, *, wait: bool = False, shared: bool = False, what: str = "",
              emit=None, log=None):
    """The `library` pool (see `pools`): exclusive and non-blocking by default,
    which is what this lock was before there were pools. Jobs take it shared."""
    return pools.hold(cfg, pools.LIBRARY, what=what, wait=wait, shared=shared,
                      emit=emit, log=log)


def _series_provider(source: str) -> providers.Provider:
    """The provider for a series URL that isn't tracked yet."""
    prov = providers.resolve_series(source)
    if prov is None:
        raise SystemExit(f"no content provider handles {source!r}")
    return prov


def _ref(c) -> ChapterRef:
    """A chapters row as the provider's ChapterRef."""
    return ChapterRef(source_id=c["source_id"], order=c["ord"], title=c["title"] or "",
                      slug=c["slug"] or "", url=c["url"] or "",
                      published_at=c["published_at"] or "", unlocked=bool(c["unlocked"]),
                      volume_id=c["volume_source_id"] or "")


def _ctx(cfg: Config, db: DB, prov: providers.Provider, s,
         bdir: str = "") -> providers.FetchContext:
    """Everything a provider may use for one tracked series."""
    ctx = providers.context(cfg, prov,
                            raw_dir=os.path.join(bdir, bundle.LAYOUT["raw"]) if bdir else "",
                            state=db.provider_state(s))
    ctx.known = [_ref(c) for c in db.chapters(s["id"])]
    return ctx


def _slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "series"


def _dir_slug(row) -> str:
    """The on-disk directory name for a series row (defence-in-depth vs. the DB)."""
    return safe_slug(row["slug"], "") or _slugify(row["title"])


def _series_cfg(cfg: Config, slug: str, bdir: str | None = None) -> Config:
    """A per-series view of the base config: bundle lexicon + TOML overlay, and
    a bundle-local segment cache.

    `bdir` is the series' bundle directory. Without it the pre-bundle locations
    under `data/` are used, so a half-migrated tree still works.
    """
    sc = cfg
    if bdir:
        lex = bundle.resolve(cfg, slug, bdir, "lexicon")
        overlay = bundle.resolve(cfg, slug, bdir, "config")
    else:
        legacy = bundle.legacy_paths(cfg, slug)
        lex, overlay = legacy["lexicon"], legacy["config"]
    if os.path.isfile(lex) and lex != cfg.general.lexicon:
        sc = copy.deepcopy(sc)
        sc.general.lexicon = lex
    if os.path.isfile(overlay):
        sc = sc.overlay(overlay)          # overlay() deep-copies
    if bdir:
        # keep synthesized segments with the series that needs them, so that
        # archiving or deleting a bundle takes its cache with it
        cache = os.path.join(bdir, bundle.LAYOUT["cache"])
        if sc is cfg:
            sc = copy.deepcopy(sc)
        sc.general.cache_dir = cache
    return sc


def _cache_cover(prov, ctx, slug: str, cover_url: str, bdir: str) -> None:
    slug = safe_slug(slug, "")
    if not (cover_url and slug):
        return
    dst = os.path.join(bdir, bundle.LAYOUT["covers"], "cover.jpg")
    if os.path.exists(dst):
        return
    data = prov.fetch_cover(cover_url, ctx)   # the provider restricts the host
    if not data:
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "wb") as fh:
        fh.write(data)


def _cache_volume_covers(prov, ctx, slug: str, volumes, bdir: str) -> None:
    """A volume can have its own cover — that's half the reason volumes are
    worth modelling. Cached beside the series cover."""
    slug = safe_slug(slug, "")
    if not slug:
        return
    base = os.path.join(bdir, bundle.LAYOUT["covers"])
    for v in volumes or []:
        if not v.cover_url:
            continue
        dst = os.path.join(base, f"cover-v{safe_slug(v.source_id, '0')}.jpg")
        if os.path.exists(dst):
            continue
        data = prov.fetch_cover(v.cover_url, ctx)
        if not data:
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as fh:
            fh.write(data)


def _chapter_view(c) -> tuple[int, str, bool, str]:
    """(order, source_id, unlocked, url) from a ChapterRef or a sqlite3.Row."""
    if hasattr(c, "order"):
        return c.order, c.source_id, bool(c.unlocked), c.url
    return c["ord"], c["source_id"], bool(c["unlocked"]), c["url"] or ""


def _norm_url(u: str) -> str:
    return (u or "").strip().lower().split("#", 1)[0].split("?", 1)[0].rstrip("/")


def _skip_through(chapters, start: str) -> int:
    """A `--from` value -> the 1-based chapter number to mark `skipped` up to.

    0 means "skip nothing". This is the only thing `--from` does now: there is
    no separate reader-position marker, just per-chapter status.
    """
    start = (start or "start").strip().lower()
    view = [_chapter_view(c) for c in chapters]
    unlocked = [o for o, _, u, _ in view if u]
    if start in ("start", "begin", "0", "all", ""):
        return 0
    if start in ("latest", "current", "caught-up"):
        return (max(unlocked) + 1) if unlocked else 0
    if "://" in start:
        # a chapter URL: exact match, else the chapter whose id is a path segment
        want = _norm_url(start)
        segs = set(want.split("/"))
        for o, _, _, url in view:
            if url and _norm_url(url) == want:
                return o + 1
        for o, sid, _, _ in view:
            if sid and sid.lower() in segs:
                return o + 1
        return 0
    if start.isdigit():
        return int(start)              # "I've already read through chapter N"
    return 0


@dataclass
class SyncResult:
    rendered: int = 0
    errors: int = 0
    skipped: int = 0            # dry run: would have run
    elsewhere: int = 0          # left to (or already done by) another run
    needs_browser: int = 0      # no page, and only the browser can fetch it


MAX_SEED_CAST_ENTRIES = 15


def _toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def add_spoken_title(path: str, title: str) -> bool:
    """Give a series' config.toml a `[general] spoken_title` if it has none (the
    title with its bracket/paren announcements removed). Returns True if it wrote.
    An existing value, even an empty one, is left alone."""
    if not os.path.exists(path):
        return False
    text = open(path, encoding="utf-8").read()
    if "spoken_title" in text:
        return False
    line = f"spoken_title = {_toml_str(short_title(title))}"
    lines = text.split("\n")
    for i, ln in enumerate(lines):
        if ln.strip() == "[general]":                   # the section exists: add the key to it
            lines.insert(i + 1, line)
            break
    else:                                                # else a new section above [voices]
        block = ["[general]",
                 "# what is said for the series title before each chapter; the source title",
                 "# with its [bracket] and (paren) announcements removed. Edit freely.",
                 line, ""]
        at = next((i for i, ln in enumerate(lines) if ln.strip().startswith("[")), len(lines))
        lines[at:at] = block
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return True


def _fetch_chapter_blocks(cfg: Config, prov, ctx, bdir: str, rows, log=print):
    """rows: chapter rows to sample. Returns (blocks, [ord fetched]).

    Reuses/populates the same raw cache `fetch` uses, so a chapter sampled here
    isn't re-fetched when it's actually rendered later. One bad chapter is
    logged and skipped, never raised.
    """
    blocks, fetched = [], []
    for c in rows:
        try:
            raw_path = _raw_path(bdir, prov, c)
            if not os.path.exists(raw_path):
                _write_raw(raw_path, prov.fetch(_ref(c), ctx))
            blocks += _load_doc(prov, ctx, c, raw_path).blocks
            fetched.append(c["ord"])
        except Exception as exc:  # noqa: BLE001 - one bad chapter shouldn't sink the rest
            log(f"  couldn't read chapter #{c['ord'] + 1}: {exc}")
    return blocks, fetched


def _cast_voices_lines(named, voices, gender, counts, default_voice, provenance: str):
    """The rows to splice into `[cast.voices]`, with provenance as a comment
    *inside* the table (not a file header) so repeated `cast update` runs leave a
    readable history of where each speaker came from."""
    shown, extra = named[:MAX_SEED_CAST_ENTRIES], named[MAX_SEED_CAST_ENTRIES:]
    lines = [f"# {provenance}"]
    for name, count in shown:
        g = {"m": "male", "f": "female"}.get(gender.get(name), "")
        note = f"{count} line(s)" + (f", {g}" if g else ", gender unclear — pick one")
        lines.append(f'{_toml_str(name):<18} = "{voices[name]}"   # {note}')
    if extra:
        lines.append(f"#   + {len(extra)} rarer speaker(s) omitted -> [cast] default")
    unattributed = counts.get("", 0)
    if unattributed:
        lines.append(f"#   {unattributed} line(s) unattributed -> "
                     f"[cast] default ({default_voice})")
    return shown, lines


def set_cast_voice(cfg: Config, slug: str, speaker: str, voice: str,
                   bdir: str = "") -> dict:
    """Assign one speaker a voice in the series overlay, non-interactively.

    The agent-facing counterpart to `cast edit`: rewrites the speaker's row in
    place if it exists (keeping its trailing comment), appends it otherwise, and
    leaves the rest of the file byte-identical. An empty `voice` means
    "listed but unassigned" -> falls through to [cast] default.
    """
    path = (bundle.resolve(cfg, slug, bdir, "config") if bdir
            else bundle.legacy_paths(cfg, slug)["config"])
    text = open(path, encoding="utf-8").read() if os.path.exists(path) else \
        pin_defaults_text(cfg, slug)

    quoted = _toml_str(speaker)
    line = f'{quoted:<18} = "{voice}"'
    out, replaced, insec = [], False, False
    for ln in text.splitlines():
        stripped = ln.strip()
        if stripped.startswith("["):
            insec = stripped == "[cast.voices]"
        elif insec and not replaced:
            key = stripped.split("=", 1)[0].strip() if "=" in stripped else ""
            if key in (quoted, speaker):
                comment = ln.split("#", 1)[1] if "#" in ln else ""
                out.append(line + (f"   #{comment}" if comment else ""))
                replaced = True
                continue
        out.append(ln)
    if not replaced:
        out = _append_cast_voices("\n".join(out) + "\n", [line]).splitlines()

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out).rstrip("\n") + "\n")
    return {"path": path, "speaker": speaker, "voice": voice,
            "action": "updated" if replaced else "added"}


def _existing_cast_voice_keys(text: str) -> set[str]:
    """Best-effort: speaker names already given a voice under [cast.voices]."""
    try:
        data = tomllib.loads(text)
    except Exception:  # noqa: BLE001 - a hand-edited file may not parse; treat as empty
        return set()
    return set((data.get("cast") or {}).get("voices") or {})


def _append_cast_voices(text: str, new_lines: list[str]) -> str:
    """Insert `new_lines` into an existing [cast.voices] table, or add one at the
    end if there isn't one — everything else in `text` is left untouched."""
    lines = text.splitlines()
    hdr = next((i for i, ln in enumerate(lines) if ln.strip() == "[cast.voices]"), None)
    if hdr is None:
        if lines and lines[-1].strip():
            lines.append("")
        return "\n".join([*lines, "[cast.voices]", *new_lines]) + "\n"
    end = len(lines)
    for j in range(hdr + 1, len(lines)):
        if lines[j].lstrip().startswith("[") and lines[j].rstrip().endswith("]"):
            end = j
            break
    while end > hdr + 1 and not lines[end - 1].strip():
        end -= 1                              # insert before trailing blank lines
    return "\n".join([*lines[:end], *new_lines, *lines[end:]]) + "\n"


def lead_of(tags, lead: str = "auto") -> str:
    """"male" or "female": the voice set for a series. `auto` reads the source's own
    tags (`Female Lead` / `Male Lead`); a series tagged both, neither, or only
    `Multiple Lead Characters` gets the male set, the global default."""
    if lead in ("male", "female"):
        return lead
    low = {str(t).strip().lower() for t in tags or []}
    return "female" if "female lead" in low and "male lead" not in low else "male"


def pin_defaults_text(cfg: Config, slug: str, lead: str = "male", title: str = "") -> str:
    """The starting content for a series config: the *resolved* voices, written
    out explicitly.

    Pinning them at init is what keeps a series sounding the same. Global
    `[voices]`/`[cast]` defaults get retuned as you start new series; without a
    pin, re-rendering chapter 12 of an old one a year later would come out in a
    different voice than 11 and 13. Same reasoning as a lockfile: record what was
    resolved, so a later change to the source doesn't silently alter the result.
    Timing/DSP are deliberately not pinned — they're global taste, and a change
    there is one you want everywhere.
    """
    cast = cfg.cast
    v, cast_default = cfg.lead_voices(lead)
    lines = [
        f"# {slug} — voices pinned at `series add` ({lead} lead set) so this series keeps",
        "# sounding the same even if the global defaults in config.toml change later.",
        "",
        *([ "[general]",
            "# what is said for the series title before each chapter; the source title",
            "# with its [bracket] and (paren) announcements removed. Edit freely.",
            f"spoken_title = {_toml_str(short_title(title))}", ""] if title else []),
        "[voices]",
        f'narrator         = "{v.narrator}"',
        f'thought          = "{v.thought}"',
        f'dialogue_default = "{v.dialogue_default}"',
        f'system_ui        = "{v.system_ui}"',
        "",
        "[cast]",
        f'default = "{cast_default}"',
    ]
    if cast.narrator:
        lines.append(f'narrator = "{cast.narrator}"')
    chat_pool = [x for x in cfg.chat.voices if x not in cfg.cast.avoid_voices]
    if chat_pool:
        pool = ", ".join(f'"{x}"' for x in chat_pool)
        lines += ["", "[chat]", f"voices = [{pool}]"]
    lines += ["", "[feed]",
              "# join this many consecutive chapters into one podcast episode (short",
              "# chapters); then `webnovel-audio episodes --scope <slug>`. 1 = one per chapter.",
              "# chapters_per_episode = 5"]
    lines += ["", "[cast.voices]",
              "# speaker -> voice. `cast update <slug> <range>` appends new ones;",
              '# an empty "" means "found, not yet assigned" -> [cast] default.', ""]
    return "\n".join(lines) + "\n"


def suggest_cast(cfg: Config, key: str, *, spans=None,
                 lo: int | None = None, hi: int | None = None,
                 write_lexicon: bool = False, apply_cast: bool = False,
                 context: int = 6, log=print) -> dict:
    """The `check` stage: sample a chapter range of a tracked series and
    an arbitrary chapter range — e.g. re-run on #50-55 once new characters show
    up, without disturbing voices you already assigned for earlier chapters.

    Also flags known heteronyms (`heteronyms.find_heteronyms`) and proper nouns
    missing from any lexicon, over the same sampled text — one pass covers all
    three questions ("who needs a voice", "what might be mispronounced by
    context", "what needs a respelling") at once. Returns a report dict;
    `write_lexicon=True` also appends the unknown names to the per-series CSV.
    """
    from . import dialogue
    from .heteronyms import find_heteronyms
    from .lexicon import Lexicon
    from .segment import find_unknown_names

    db = _db(cfg)
    try:
        s = db.get_series(key)
        if not s:
            raise SystemExit(f"no tracked series matching {key!r}")
        slug = _dir_slug(s)
        if spans is None:
            spans = [(lo, hi)] if (lo is not None or hi is not None) else []
        if not spans:
            spans = [(None, cfg.cast.seed_chapters)]
        sample = [c for c in db.select(s["id"], spans) if c["unlocked"]]
        empty = {"slug": slug, "title": s["title"], "chapters_sampled": [], "cast": {},
                 "heteronyms": [], "lexicon_candidates": [], "overlay_path": None,
                 "overlay_action": "none"}
        if not sample:
            log(f"{s['title']}: no chapters in that range")
            return empty

        prov = providers.get(s["provider"])
        bdir = bundle.bundle_dir(cfg, s)
        blocks, fetched = _fetch_chapter_blocks(cfg, prov, _ctx(cfg, db, prov, s, bdir),
                                                bdir, sample, log=log)
        if not fetched:
            log(f"{s['title']}: no chapters could be sampled")
            return empty

        scfg = _series_cfg(cfg, slug, bdir)    # respects voices/lexicon already assigned
        counts, gender = dialogue.discover(blocks, scfg)
        named = sorted(((k, v) for k, v in counts.items() if k), key=lambda kv: -kv[1])
        voices = dialogue.suggest_voices(dict(named), gender, scfg) if named else {}

        text = "\n".join(b.text for b in blocks if b.kind == "paragraph")
        heteronyms = find_heteronyms(text, context=context)

        series_lex = bundle.resolve(cfg, slug, bdir, "lexicon")
        known: set[str] = set()
        base_lex = scfg.general.base_lexicon
        if base_lex and os.path.exists(base_lex):
            known |= Lexicon.load(base_lex).surfaces()
        if os.path.exists(series_lex):
            known |= Lexicon.load(series_lex).surfaces()
        candidates = [n for n, _ in find_unknown_names(blocks, known)]

        overlay_path = bundle.resolve(cfg, slug, bdir, "config")
        existing_text = open(overlay_path, encoding="utf-8").read() \
            if os.path.exists(overlay_path) else ""
        existing_keys = _existing_cast_voice_keys(existing_text) if existing_text else set()
        new_named = [(n, c) for n, c in named if n not in existing_keys]

        overlay_action = "unchanged"
        if new_named and not apply_cast:
            overlay_action = "would-add"
        elif new_named:
            default_voice = scfg.cast.default or scfg.voices.dialogue_default
            lo_n, hi_n = sample[0]["ord"] + 1, sample[-1]["ord"] + 1
            _, new_lines = _cast_voices_lines(
                new_named, voices, gender, counts, default_voice,
                f"from chapters {lo_n}-{hi_n} ({len(fetched)} sampled)")
            if not existing_text:
                os.makedirs(os.path.dirname(overlay_path), exist_ok=True)
                existing_text = pin_defaults_text(scfg, slug)
                overlay_action = "created"
            else:
                overlay_action = "appended"
            with open(overlay_path, "w", encoding="utf-8") as fh:
                fh.write(_append_cast_voices(existing_text, new_lines))

        log(f"{s['title']}: sampled chapters {sample[0]['ord'] + 1}-{sample[-1]['ord'] + 1} "
            f"({len(fetched)} chapter(s), {len(sample) - len(fetched)} failed)")
        return {
            "slug": slug, "title": s["title"],
            "chapters_sampled": [o + 1 for o in fetched],
            "cast": {n: {"voice": voices[n], "count": c, "gender": gender.get(n) or "?",
                        "new": n not in existing_keys} for n, c in named},
            "heteronyms": [{"word": w, "count": c, "context": ctx} for w, c, ctx in heteronyms],
            "lexicon_candidates": candidates,
            "overlay_path": overlay_path if new_named else (overlay_path if existing_text else None),
            "overlay_action": overlay_action,
        }
    finally:
        db.close()


class SlugError(ValueError):
    """A requested slug is malformed or already in use."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def check_slug(cfg: Config, db: DB, slug: str, *, mine: int | None = None) -> None:
    """Raise SlugError unless `slug` can be this series' handle: well-formed, not
    held (now or formerly) by another series, and not an unrelated directory
    already sitting in the library. `mine` is the series' own id on a rename."""
    from .safepath import valid_slug
    why = valid_slug(slug)
    if why:
        raise SlugError("bad_slug", f"{slug!r}: {why}")
    owner = db.slug_owner(slug)
    if owner is not None and owner["id"] != mine:
        raise SlugError("slug_taken", f"{slug!r} already belongs to {owner['title']!r}")
    d = os.path.join(os.path.expanduser(cfg.library.library_dir), slug)
    if os.path.exists(d) and not (mine is not None and db.series_by_id(mine)["path"]
                                  and os.path.abspath(db.series_by_id(mine)["path"])
                                  == os.path.abspath(d)):
        raise SlugError("slug_taken", f"{d} already exists in the library")


def preview_series(cfg: Config, url: str, page: str | None = None) -> dict:
    """What `series add` would do, without doing it: read the series page and
    report the title, chapter count and the slug it would be tracked under.
    `page` is the series page already read (by a browser), for a source that is
    not fetched directly."""
    from .safepath import series_slug
    prov = _series_provider(url)
    db = _db(cfg)
    try:
        ctx = providers.context(cfg, prov)
        fi = prov.parse_series_page(page, url) if page else prov.series(url, ctx)
        fi.provider = prov.name
        if not fi.source_id or not fi.chapters:
            raise SystemExit(f"could not read a series + chapter list from {url}")
        have = db.find_series(prov.name, fi.source_id)
        slug = series_slug(fi.title, fi.slug)
        out = {"title": fi.title, "author": fi.author, "provider": fi.provider,
               "chapters": len(fi.chapters), "slug": have["slug"] if have else slug,
               "tracked": bool(have), "slug_free": True,
               "lead": lead_of(fi.tags), "tags": list(fi.tags or [])}
        if not have:
            try:
                check_slug(cfg, db, slug)
            except SlugError as exc:
                out["slug_free"], out["slug_problem"] = False, exc.message
        return out
    finally:
        db.close()


def add_series(cfg: Config, url: str, start: str = "latest", log=print,
               slug: str | None = None, page: str | None = None,
               lead: str = "auto") -> dict:
    """Register a series: metadata + chapter list only. No chapter downloads —
    `fetch`/`parse`/`check`/`render` are separate, explicit stages.

    `lead` picks the voice set pinned into the series: male, female, or auto (from the
    source's `Female Lead` / `Male Lead` tag). `slug` overrides the handle derived from
    the title (new series only). `page`
    is the series page already read (by a browser), for a source that is not
    fetched directly."""
    prov = _series_provider(url)
    db = _db(cfg)
    try:
        ctx = providers.context(cfg, prov)
        fi = prov.parse_series_page(page, url) if page else prov.series(url, ctx)
        fi.provider = prov.name
        if not fi.source_id or not fi.chapters:
            raise SystemExit(f"could not read a series + chapter list from {url}")
        if slug and not db.find_series(prov.name, fi.source_id):
            check_slug(cfg, db, slug)
        sid = db.upsert_series(fi, slug=slug)
        db.replace_volumes(sid, fi.volumes)
        new = db.replace_chapters(sid, fi.chapters)
        through = _skip_through(fi.chapters, start)
        if through:
            db.set_status([c["id"] for c in db.range(sid, None, through)
                           if c["status"] == "new"], "skipped")
        row = db.series_by_id(sid)
        bdir = bundle.bundle_dir(cfg, row)
        _cache_cover(prov, ctx, fi.slug, fi.cover_url, bdir)
        _cache_volume_covers(prov, ctx, fi.slug, fi.volumes, bdir)
        pend = len(db.pending(sid))

        # pin the resolved voices now, so this series keeps sounding the same
        # when the global defaults are retuned later (see pin_defaults_text)
        slug = _dir_slug(row)
        picked = lead_of(fi.tags, lead)
        overlay = os.path.join(bdir, bundle.LAYOUT["config"])
        if not os.path.exists(overlay):
            os.makedirs(os.path.dirname(overlay), exist_ok=True)
            with open(overlay, "w", encoding="utf-8") as fh:
                fh.write(pin_defaults_text(cfg, slug, picked, fi.title))
            log(f"  voices pinned -> {overlay}  ({picked} lead set"
                f"{', from the tags' if lead == 'auto' else ''})")
        # an empty but *named* lexicon, so the editor pane shows which series
        # is open and the format is documented where it is used
        lexicon = os.path.join(bdir, bundle.LAYOUT["lexicon"])
        if not os.path.exists(lexicon):
            from .lexicon import Lexicon
            os.makedirs(os.path.dirname(lexicon), exist_ok=True)
            with open(lexicon, "w", encoding="utf-8") as fh:
                fh.write(Lexicon.starter_text(slug, cfg.general.base_lexicon))
            log(f"  lexicon    -> {lexicon}")
        bundle.sync_bundle(cfg, db, row)
        log(f"added: {fi.title}")
        log(f"  {len(fi.chapters)} chapters ({new} new), "
            f"{through} skipped, {pend} outstanding")
        log(f"  next:  webnovel-audio fetch --target {row['slug']} --range 1-10")
        return {"slug": row["slug"], "title": fi.title, "provider": fi.provider,
                "lead": picked, "chapters": len(fi.chapters), "new": new,
                "skipped": through, "pending": pend}
    finally:
        db.close()


def rename_series(cfg: Config, db: DB, key: str, new_slug: str, *, move: bool = False,
                  dry_run: bool = False, wait: bool = False) -> dict:
    """Give a tracked series a new slug.

    The slug is the CLI handle and the feed/player URL segment; the bundle
    directory is separate (the DB records its path), so by default only the handle
    changes. `move` also renames the directory to match. The old slug is kept as an
    alias, so an existing podcast subscription to /feed/<old>.xml still resolves.
    Refuses while a sync or render is running: it would be writing to the paths
    this changes: it takes the `library` pool exclusively, and by default does not
    queue for it (a rename is quick, and the UI waits on its answer)."""
    s = db.get_series(key)
    if not s:
        raise SlugError("no_such_series", f"no tracked series matching {key!r}")
    old = s["slug"]
    check_slug(cfg, db, new_slug, mine=s["id"])
    old_dir = bundle.bundle_dir(cfg, s)
    new_dir = os.path.join(os.path.dirname(old_dir), new_slug)
    moving = move and os.path.abspath(old_dir) != os.path.abspath(new_dir)
    if moving and os.path.exists(new_dir):
        raise SlugError("slug_taken", f"{new_dir} already exists")
    plan = {"ok": True, "dry_run": dry_run, "title": s["title"], "old_slug": old,
            "slug": new_slug, "alias_kept": old != new_slug,
            "moved": bool(moving), "from": old_dir, "to": new_dir if moving else old_dir}
    if dry_run or (old == new_slug and not moving):
        return plan
    with pools.hold(cfg, pools.LIBRARY, what=f"series rename {old} -> {new_slug}",
                    wait=wait):
        if moving and os.path.isdir(old_dir):
            os.rename(old_dir, new_dir)
            db.set_bundle(s["id"], new_dir)
            for c in db.chapters(s["id"]):
                upd = {col: new_dir + c[col][len(old_dir):]
                       for col in bundle._PATH_COLS
                       if c[col] and c[col].startswith(old_dir + os.sep)}
                if upd:
                    db.con.execute(
                        f"UPDATE chapters SET {', '.join(f'{k}=?' for k in upd)} WHERE id=?",
                        (*upd.values(), c["id"]))
            db.con.commit()
        elif moving:
            plan["moved"] = False        # nothing on disk to move
        db.rename_series(s["id"], new_slug)
        bundle.sync_bundle(cfg, db, db.series_by_id(s["id"]))   # manifest.toml + state.json
    return plan


def _refresh_one(cfg: Config, db: DB, s):
    """Re-read one tracked series' metadata and chapter list from its source.
    Returns (new chapter count, SeriesInfo)."""
    prov = providers.get(s["provider"])
    bdir = bundle.bundle_dir(cfg, s)
    ctx = _ctx(cfg, db, prov, s, bdir)
    fi = prov.series(s["url"], ctx)
    fi.provider = prov.name
    return _apply_series_info(db, prov, ctx, s, bdir, fi), fi


def _apply_series_info(db: DB, prov, ctx, s, bdir: str, fi) -> int:
    """Store a freshly read SeriesInfo for tracked series `s`; returns how many
    chapters are new."""
    # refresh the series metadata too, not just the chapter list: tags,
    # warnings, status and rating all drift, and a series added before
    # those columns existed would otherwise stay null forever
    db.upsert_series(fi)
    db.replace_volumes(s["id"], fi.volumes)
    new = db.replace_chapters(s["id"], fi.chapters)
    _cache_cover(prov, ctx, fi.slug, fi.cover_url, bdir)
    _cache_volume_covers(prov, ctx, fi.slug, fi.volumes, bdir)
    return new


def refresh(cfg: Config, key: str | None = None, log=print) -> list[dict]:
    db = _db(cfg)
    out: list[dict] = []
    try:
        targets = [db.get_series(key)] if key else db.list_series()
        for s in filter(None, targets):
            if providers.get(s["provider"]).browser_only:
                log(f"{s['title']}: read through the browser, not refreshed here "
                    f"(`webnovel-audio grab --scope {s['slug']}`)")
                continue
            new, fi = _refresh_one(cfg, db, s)
            log(f"{s['title']}: {len(fi.chapters)} chapters (+{new} new)")
            bundle.sync_bundle(cfg, db, db.series_by_id(s["id"]))
            out.append({"slug": fi.slug, "title": fi.title,
                        "chapters": len(fi.chapters), "new": new})
        return out
    finally:
        db.close()


def make_book(cfg: Config, key: str, *, first: int | None = None, last: int | None = None,
              out: str | None = None, log=print) -> str:
    from .package import build_m4b

    db = _db(cfg)
    try:
        s = db.get_series(key)
        if not s:
            raise SystemExit(f"no tracked series matching {key!r}")
        rows = [c for c in db.chapters(s["id"]) if c["status"] == "rendered"]
        if first is not None:
            rows = [c for c in rows if c["ord"] + 1 >= first]
        if last is not None:
            rows = [c for c in rows if c["ord"] + 1 <= last]
        if not rows:
            raise SystemExit("no rendered chapters in that range")
        lo, hi = rows[0]["ord"] + 1, rows[-1]["ord"] + 1
        span = f"{lo}-{hi}" if lo != hi else str(lo)
        bdir = bundle.bundle_dir(cfg, s)
        slug = _dir_slug(s)
        out = out or os.path.join(bdir, f"{slug}-ch{span}.m4b")
        cover = bundle.resolve(cfg, slug, bdir, "covers")
        cover = os.path.join(cover, "cover.jpg") if os.path.isdir(cover) else cover
        return build_m4b(rows, out, title=f"{s['title']} ({span})", author=s["author"] or "",
                         cover_path=cover if os.path.exists(cover) else None,
                         bitrate=cfg.book.bitrate, log=log)
    finally:
        db.close()


def write_feeds(cfg: Config, key: str | None = None, out_dir: str | None = None,
                base_url: str = "", log=print) -> list[str]:
    from . import episodes
    from .feed import build_feed

    db = _db(cfg)
    written: list[str] = []
    try:
        lib = os.path.expanduser(cfg.library.library_dir)
        out_dir = out_dir or os.path.join(lib, "_feeds")
        os.makedirs(out_dir, exist_ok=True)
        targets = [db.get_series(key)] if key else db.list_series()
        for s in filter(None, targets):
            base = (base_url or cfg.serve.base_url).rstrip("/")
            dslug = _dir_slug(s)
            bdir = bundle.bundle_dir(cfg, s)
            cover_local = os.path.exists(
                os.path.join(bdir, bundle.LAYOUT["covers"], "cover.jpg")) or \
                os.path.exists(os.path.join(bdir, "cover.jpg"))
            xml = build_feed(s, db.chapters(s["id"]), base or "http://localhost:8080",
                             number_titles=_series_cfg(cfg, dslug, bdir).feed.number_titles,
                             volumes=db.volume_map(s["id"]),
                             self_url=f"{base}/feed/{dslug}.xml" if base else "",
                             cover_local=cover_local,
                             episodes=episodes.for_feed(cfg, db, s))
            path = os.path.join(out_dir, f"{dslug}.xml")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(xml)
            written.append(path)
            log(f"wrote {path}")
        return written
    finally:
        db.close()




# --- the pipeline ----------------------------------------------------------
#
# One engine drives every stage. A chapter walks new -> fetched -> parsed ->
# rendered; `_advance` runs whatever is missing to reach `upto`, so a stage
# always pulls its own inputs (`render 20-30` on unfetched chapters fetches
# them). `force` redoes only the *named* stage — the earlier ones stay cached,
# so re-rendering never re-downloads.

def _raw_path(bdir: str, prov, c) -> str:
    return os.path.join(bdir, bundle.LAYOUT["raw"],
                        f"{safe_slug(c['source_id'], 'chapter')}{prov.raw_ext}")


def compact_range(numbers) -> str:
    """[12, 40, 41, 42, 43, 44] -> "12,40-44" (what `--range` accepts)."""
    nums = sorted(set(numbers))
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else f"{nums[i]}-{nums[j]}")
        i = j + 1
    return ",".join(out)


_VERB = {"fetched": "fetch", "parsed": "parse", "rendered": "render"}


def held_page(bdir: str, prov, c) -> str | None:
    """The chapter's saved page, if there is one: where the DB says, or where a
    fetch would put it (a page filed while the DB never heard)."""
    if c["raw_path"] and os.path.exists(c["raw_path"]):
        return c["raw_path"]
    p = _raw_path(bdir, prov, c)
    return p if os.path.exists(p) else None


def needs_browser(cfg: Config, db: DB, s, stage: str, spans) -> list:
    """The chapters of an explicit selection that only the browser can bring:
    none unless the series is read through the browser. `fetch` re-reads every
    page it is given (as it does over HTTP); `parse`/`render` need only the
    pages not held. A `skipped` chapter is never sent for: opening the browser
    for a hiatus notice inside a select-all is not what was asked."""
    prov = providers.get(s["provider"])
    if not prov.browser_only or not spans:
        return []
    rows = [c for c in db.select(s["id"], spans) if c["status"] != "skipped"]
    if stage == "fetched":
        return list(rows)
    bdir = bundle.bundle_dir(cfg, s)
    return [c for c in rows if held_page(bdir, prov, c) is None]


def _out_stem(bdir: str, c) -> str:
    name = f"{c['ord'] + 1:03d}-{safe_slug(c['slug'], c['source_id'])}"
    return os.path.join(bdir, bundle.LAYOUT["chapters"], name)


ChapterLocked = providers.ChapterLocked


def _write_raw(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _load_doc(prov, ctx, c, raw_path: str):
    """The cached raw artifact, parsed by the provider that fetched it."""
    raw = open(raw_path, encoding="utf-8").read()
    return stamp_provenance(prov.parse(raw, _ref(c), ctx), raw, source_path=raw_path)


def _md_extra(prov, c) -> dict:
    return {"chapter": c["ord"] + 1, "published": c["published_at"] or "",
            "provider": prov.name, "source_id": c["source_id"]}


def _no_pool(_name, _what=""):
    return contextlib.nullcontext()


def _do_fetch(cfg, db, prov, ctx, bdir, c, *, force=False, hold=_no_pool) -> str:
    path = _raw_path(bdir, prov, c)
    if force or not os.path.exists(path):
        # one page at a time per site across every job (`net-<provider>`: the
        # site's politeness budget); an account problem surfaces here, where
        # it's actionable
        with hold(pools.net_pool(prov.name), f"fetch #{c['ord'] + 1}"):
            prov.check_fetchable(_ref(c), ctx)
            text = prov.fetch(_ref(c), ctx)
        _write_raw(path, text)
    db.mark_stage(c["id"], "fetched", raw_path=path)
    return path


def _ingest_series_page(cfg, db, prov, raw) -> dict:
    """A series page saved from a browser: what `series refresh` would have read."""
    sid = prov.identify_series(raw)
    s = db.find_series(prov.name, sid)
    if s is None:
        return {"result": "skipped", "detail": f"{prov.name} series {sid} is not tracked"}
    bdir = bundle.bundle_dir(cfg, s)
    ctx = _ctx(cfg, db, prov, s, bdir)
    try:
        fi = prov.parse_series_page(raw, s["url"])
    except Exception as exc:                       # providers raise SystemExit too
        return {"result": "rejected", "detail": f"could not read a series page ({exc})"}
    if not fi.chapters:
        return {"result": "rejected", "detail": "no chapter list in that page"}
    # a browser can be served a different layout from the one we parse, so a
    # field the page did not yield keeps what we already hold
    for f in ("author", "author_url", "status", "cover_url", "rating"):
        if not getattr(fi, f):
            setattr(fi, f, s[f] if f in s.keys() else getattr(fi, f))
    for f in ("tags", "warnings"):
        if not getattr(fi, f) and s[f]:
            setattr(fi, f, json.loads(s[f]))
    fi.provider = prov.name
    new = _apply_series_info(db, prov, ctx, s, bdir, fi)
    bundle.sync_bundle(cfg, db, db.series_by_id(s["id"]))
    detail = f"{s['slug']}: {len(fi.chapters)} chapters (+{new} new)"
    pos = prov.reading_position(raw)
    if pos:
        c = db.con.execute("SELECT ord FROM chapters WHERE series_id=? AND source_id=?",
                           (s["id"], pos)).fetchone()
        if c:
            detail += f"; the site has you at #{c['ord'] + 1}"
    return {"result": "ingested", "detail": detail, "series": s["slug"],
            "kind": "series", "new": new}


def ingest_raw(cfg: Config, db: DB, raw: str, *, force: bool = False) -> dict:
    """File one page saved from a browser; says what became of it.

    The page is matched to a tracked chapter (or series) by the ids in the page
    itself, checked to be a chapter and not a bot-check, written where `fetch`
    would have put it and the chapter marked fetched. A chapter we already hold is
    left alone unless `force`. Returns {"result": ingested | have | skipped |
    rejected, "detail": ..., and series/number/kind when known}.
    """
    from .providers.http import bot_check

    check = bot_check(raw.encode("utf-8", "replace"))
    if check:
        return {"result": "rejected", "detail": f"a {check} bot-check page, not a chapter"}
    prov = providers.for_raw(raw)
    ids = prov.identify(raw) if prov else None
    if not ids and prov and prov.identify_series(raw):
        return _ingest_series_page(cfg, db, prov, raw)
    if not ids:
        return {"result": "skipped",
                "detail": "not a chapter or series page from a site we know"}
    s = db.find_series(prov.name, ids[0])
    if s is None:
        return {"result": "skipped", "detail": f"{prov.name} series {ids[0]} is not tracked"}
    c = db.con.execute("SELECT * FROM chapters WHERE series_id=? AND source_id=?",
                       (s["id"], ids[1])).fetchone()
    if c is None:
        return {"result": "skipped", "detail": f"{s['slug']} has no chapter {ids[1]} "
                                               "(run `series refresh`)"}
    bdir = bundle.bundle_dir(cfg, s)
    target = _raw_path(bdir, prov, c)
    tag = {"series": s["slug"], "number": c["ord"] + 1, "kind": "chapter",
           "title": c["title"], "was": c["status"]}
    if os.path.exists(target) and not force:
        if c["status"] == "new":            # the page is cached but the database never heard
            db.mark_stage(c["id"], "fetched", raw_path=target)
        return {"result": "have", "detail": f"{s['slug']} #{c['ord'] + 1} is already fetched", **tag}
    try:
        prov.parse(raw, _ref(c), _ctx(cfg, db, prov, s, bdir))
    except (SystemExit, Exception) as exc:      # providers raise SystemExit
        return {"result": "rejected", "detail": f"no chapter text found ({exc})", **tag}
    _write_raw(target, raw)
    db.mark_stage(c["id"], "fetched", raw_path=target)
    return {"result": "ingested", "detail": f"{s['slug']} #{c['ord'] + 1} {c['title']}", **tag}


def ingest_pages(cfg: Config, directory: str, *, force: bool = False,
                 log=print) -> list[dict]:
    """File chapter and series pages saved from a browser into the raw cache.

    The fetch stage for a site that will not talk to us: the page was read in a
    real browser and saved to `directory`. Done files move to `directory/done/`.
    Returns one {file, result, detail, ...} per page.
    """
    directory = os.path.expanduser(directory)
    done_dir = os.path.join(directory, "done")
    db = _db(cfg)
    out: list[dict] = []
    try:
        names = sorted(n for n in os.listdir(directory)
                       if n.lower().endswith((".html", ".htm")))
        for name in names:
            path = os.path.join(directory, name)
            with open(path, encoding="utf-8", errors="replace") as fh:
                raw = fh.read()
            r = ingest_raw(cfg, db, raw, force=force)
            out.append({"file": name, **r})
            log(f"  {name}: {r['result']}" + (f" — {r['detail']}" if r["detail"] else ""))
            if r["result"] in ("ingested", "have"):
                os.makedirs(done_dir, exist_ok=True)
                os.replace(path, os.path.join(done_dir, name))
    finally:
        db.close()
    return out


def _do_parse(cfg, db, prov, ctx, bdir, c, raw_path, *, force=False) -> str:
    stem = _out_stem(bdir, c)
    md_path = stem + ".md"
    if force or not os.path.exists(md_path):
        doc = _load_doc(prov, ctx, c, raw_path)
        # a chapter page names the author too; it corrects a series credited to
        # the wrong person by an older parser
        if doc.author:
            db.set_series_credits(c["series_id"], doc.author, doc.meta.get("author_url", ""),
                                  doc.meta.get("support_urls"))
        os.makedirs(os.path.dirname(md_path), exist_ok=True)
        pipeline.write_markdown(doc, stem, stage="parse", md_meta=_md_extra(prov, c))
    db.mark_stage(c["id"], "parsed",
                  text_path=md_path if os.path.exists(md_path) else None)
    return md_path


def _row_col(row, name, default=""):
    try:
        return row[name] if name in row.keys() else default
    except (AttributeError, TypeError, IndexError, KeyError):
        return default


def _opus_tags(scfg, series_row, c, vol_info=None, rendered_at=None,
               fingerprint: str = "") -> dict:
    """Series/chapter provenance for the Opus stream (Vorbis comments).

    Verified to round-trip through libopus, custom keys included. No synopsis —
    that's the author's text; the source URL stands in for it.
    """
    keys = series_row.keys()
    warnings = []
    if "warnings" in keys and series_row["warnings"]:
        try:
            warnings = json.loads(series_row["warnings"]) or []
        except (ValueError, TypeError):
            warnings = []
    tags = []
    if "tags" in keys and series_row["tags"]:
        try:
            tags = json.loads(series_row["tags"]) or []
        except (ValueError, TypeError):
            tags = []
    from .feed import numbered_title

    vol = vol_info or {}
    out = {
        # volume-relative track when the chapter is in a volume, else global
        "TRACKNUMBER": str(c["volume_chapter"] or c["ord"] + 1),
        "DATE": (c["published_at"] or "")[:10],      # the chapter's publish date
        "PERFORMER": scfg.cast.narrator or scfg.voices.narrator,
        "ORGANIZATION": "webnovel-audio (Kokoro-82M)",
        # when the audio was actually made — never "now", or a retag would
        # silently rewrite real provenance
        "RENDERED_AT": rendered_at or time.strftime("%Y-%m-%dT%H:%M:%S"),
        # which synth generation made this: a model or espeak bump changes it,
        # and a series spanning two is acoustically inconsistent
        "SYNTH_MODEL": fingerprint or _row_col(c, "synth_fingerprint") or "",
        "CONTENT_WARNING": "; ".join(warnings),
        "KEYWORDS": "; ".join(tags[:20]),
        "VOLUME": vol.get("title", ""),
        "VOLUME_INDEX": str(vol["index"]) if vol.get("index") else "",
    }
    if c["title"]:
        # the feed's title, so a player reading the file shows the same
        out["title"] = numbered_title(c["title"], c["ord"] + 1, mode=scfg.feed.number_titles)
    if vol.get("title"):
        out["album"] = f'{series_row["title"]} — {vol["title"]}'
    return {k: v for k, v in out.items() if v}


@dataclass
class _RenderJob:
    job: "pipeline.Job"
    out_path: str
    started: str
    fp: str
    scfg: Config


@dataclass
class _Deferred:
    """A chapter whose audio is being mastered on a worker thread; `run_stage`
    settles it (marks the stage, emits the event) once the future is done."""
    ev: dict
    c: object
    rj: _RenderJob
    fut: object


def _prepare_render(cfg, db, prov, ctx, scfg, bdir, c, raw_path, *, backend="kokoro",
                    series_row=None, vol_info=None, skip_unchanged=False) -> _RenderJob:
    """Synthesize and assemble a chapter (every core); mastering is `pipeline.master`."""
    out_path = _out_stem(bdir, c) + ".opus"
    started = time.strftime("%Y-%m-%dT%H:%M:%S")
    from . import cache as _cache
    fp = _cache.current_fingerprint(scfg, backend)
    job = pipeline.prepare(_load_doc(prov, ctx, c, raw_path), out_path, scfg, backend=backend,
                           md_meta=_md_extra(prov, c),
                           tags=(_opus_tags(scfg, series_row, c, vol_info,
                                            rendered_at=started, fingerprint=fp)
                                 if series_row is not None else None),
                           log=lambda *_: None, skip_unchanged=skip_unchanged, fingerprint=fp)
    return _RenderJob(job, out_path, started, fp, scfg)


def _finish_render(db, c, rj: _RenderJob, rep) -> tuple[str, float, object]:
    """Record a mastered chapter in the DB. An unchanged one was left as it was."""
    if rep.skipped:
        if c["status"] != "rendered":
            db.mark_stage(c["id"], "rendered", audio_path=rj.out_path)
        return rj.out_path, c["duration_s"] or 0.0, rep
    db.mark_stage(c["id"], "rendered", audio_path=rj.out_path,
                  duration_s=rep.audio_seconds or None,
                  narrator=rj.scfg.cast.narrator or rj.scfg.voices.narrator,
                  synth_fingerprint=rj.fp,
                  render_started_at=rj.started,
                  render_ended_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    return rj.out_path, rep.audio_seconds, rep


def _fill_render_event(ev: dict, db, c, rj: _RenderJob, rep) -> None:
    path, secs, rep = _finish_render(db, c, rj, rep)
    ev["path"] = path
    ev["audio_seconds"] = round(secs, 1)
    # a fully cached re-render finishes in seconds; say so, or it looks wrong
    ev["cached_segments"] = rep.cached_segments
    ev["total_segments"] = rep.total_segments
    if rep.skipped:
        ev["unchanged"] = True
    ev["result"] = "ok"


def _status_of(db, chapter_id: int) -> str:
    row = db.con.execute("SELECT status FROM chapters WHERE id=?", (chapter_id,)).fetchone()
    return row["status"] if row else ""


class _DoneElsewhere(Exception):
    """Another run brought this chapter to the stage while this one waited."""


def _advance(cfg, db, prov, ctx, scfg, bdir, c, *, upto, force=False, backend="kokoro",
             series_row=None, vol_map=None, master_pool=None, skip_unchanged=False,
             hold=_no_pool, recheck=None):
    """Walk one chapter up to `upto`. Returns an event dict for the caller, or a
    `_Deferred` when mastering was handed to `master_pool`.

    `hold(pool, what)` is the context holding a resource pool: `net-*` around
    the page fetch, `synth` around synthesis + assembly (not mastering, which
    runs on `master_pool`). `recheck(c)`, asked once `synth` is held, is true
    when another run rendered the chapter meanwhile (raises `_DoneElsewhere`)."""
    from .db import stage_rank

    have = stage_rank(c["status"])
    want = stage_rank(upto)
    ev = {"number": c["ord"] + 1, "title": c["title"], "stage": upto}

    raw = c["raw_path"] if c["raw_path"] and os.path.exists(c["raw_path"]) else None
    if want >= stage_rank("fetched"):
        if raw is None or (force and upto == "fetched"):
            raw = _do_fetch(cfg, db, prov, ctx, bdir, c, force=force and upto == "fetched",
                            hold=hold)
            ev["fetched"] = True
        elif have < stage_rank("fetched"):
            db.mark_stage(c["id"], "fetched", raw_path=raw)
    if want >= stage_rank("parsed"):
        md = _do_parse(cfg, db, prov, ctx, bdir, c, raw, force=force and upto == "parsed")
        ev["parsed"] = True
        if os.path.exists(md):
            ev["text_path"] = md
    if want >= stage_rank("rendered"):
        vol = (vol_map or {}).get(c["volume_source_id"]) if c["volume_source_id"] else None
        slug = f"{series_row['slug']} " if series_row is not None else ""
        with hold("synth", f"render {slug}#{c['ord'] + 1}"):
            if recheck is not None and recheck(c):
                raise _DoneElsewhere()
            rj = _prepare_render(cfg, db, prov, ctx, scfg, bdir, c, raw, backend=backend,
                                 series_row=series_row, vol_info=vol,
                                 skip_unchanged=skip_unchanged)
        if master_pool is not None and rj.job.wav is not None:
            return _Deferred(ev, c, rj, master_pool.submit(pipeline.master, rj.job))
        _fill_render_event(ev, db, c, rj, pipeline.master(rj.job))
    ev["result"] = "ok"
    return ev


def run_stage(cfg: Config, stage: str, key: str | None = None, *,
              spans=None, lo: int | None = None, hi: int | None = None,
              limit: int | None = None,
              backend: str | None = None, dry_run: bool = False,
              refresh_first: bool = False, force_render: bool = False,
              wait: bool = True, log=print, emit=None) -> SyncResult:
    """Run one pipeline stage over a series (or every enabled series).

    An explicit range is imperative: those exact chapters, whatever their state.
    No range is declarative: whatever hasn't reached `stage` yet.

    Rendering is overlapped: while one chapter is being loudness-mastered (one
    thread of ffmpeg) the next is already synthesizing, up to `[audio] master_jobs`
    in flight. A chapter whose audio recipe is unchanged is left alone unless
    `force_render`.

    Resources are held per chapter (`pools`): `synth` around each chapter's
    synthesis, `net-<provider>` around each page fetch; `wait=False` raises
    `pools.PoolBusy` instead of queueing. Each chapter is claimed while it is
    worked on, and a declarative run skips one another run has claimed or has
    finished since this run made its list, so two `sync`s do the work once.
    The caller holds the `library` pool.
    """
    _emit = emit or (lambda _d: None)
    from .db import stage_rank

    def hold(name, what=""):
        return pools.hold(cfg, name, what=what, wait=wait, emit=_emit, log=log)

    claimed: set[int] = set()

    def unclaim(chapter_id):
        if chapter_id in claimed:
            claimed.discard(chapter_id)
            pools.release_chapter(cfg, chapter_id)

    def reached(chapter_id) -> bool:
        return stage_rank(_status_of(db, chapter_id)) >= stage_rank(stage)
    if spans is None:
        spans = [(lo, hi)] if (lo is not None or hi is not None) else []
    explicit = bool(spans)
    backend = backend or cfg.synth.backend
    db = _db(cfg)
    res = SyncResult()
    jobs = max(1, int(cfg.audio.master_jobs))
    pool = ThreadPoolExecutor(max_workers=jobs) if stage == "rendered" and not dry_run and jobs > 1 \
        else None
    pending: list[tuple] = []                     # (_Deferred, slug, number, started_at)
    checked = False                               # the environment, checked before the first chapter

    def finish_ok(c, slug, num, t0, ev):
        unclaim(c["id"])
        res.rendered += 1
        ev["was"], ev["status"] = c["status"], _status_of(db, c["id"])
        hit, tot = ev.get("cached_segments"), ev.get("total_segments")
        if ev.get("unchanged"):
            log(f"      #{num} unchanged: nothing that affects the audio changed, not re-rendered")
        elif hit:
            # a fully cached re-render finishes in seconds; without this it just
            # looks like the render silently skipped. Numbered because mastering
            # overlaps: this line can arrive after the next chapter's header.
            log(f"      #{num}: {hit}/{tot} segments from cache")
        _emit({"event": "chapter", "slug": slug,
               "elapsed_seconds": round(time.time() - t0, 1), **ev})

    def finish_err(c, slug, num, exc):
        db.mark(c["id"], "error", error=str(exc)[:400], error_stage=stage)
        unclaim(c["id"])
        res.errors += 1
        log(f"    ! error: {exc}")
        _emit({"event": "chapter", "slug": slug, "number": num,
               "title": c["title"], "result": "error", "stage": stage,
               "was": c["status"], "status": "error", "error": str(exc)[:400]})

    def elsewhere(c, slug, num, why):
        unclaim(c["id"])
        res.elsewhere += 1
        log(f"  #{num} skipped: {why}")
        _emit({"event": "chapter", "slug": slug, "number": num, "title": c["title"],
               "result": "skipped", "stage": stage, "reason": why})

    browser_wanted: dict[str, list[int]] = {}

    def needs_browser_(c, slug, num):
        # not the chapter's fault: its state is left as it was
        unclaim(c["id"])
        res.needs_browser += 1
        browser_wanted.setdefault(slug, []).append(num)
        log("    needs the browser: not fetched")
        _emit({"event": "chapter", "slug": slug, "number": num, "title": c["title"],
               "result": "needs-browser", "stage": stage, "was": c["status"],
               "status": c["status"]})

    def settle(item):
        d, slug, num, t0 = item
        try:
            _fill_render_event(d.ev, db, d.c, d.rj, d.fut.result())
            finish_ok(d.c, slug, num, t0, d.ev)
        except Exception as exc:  # noqa: BLE001 - keep the batch going
            finish_err(d.c, slug, num, exc)

    def drain(limit: int = 0):
        """Settle every chapter whose mastering has finished, then wait until at
        most `limit` are still in flight. DB writes stay on this thread."""
        while pending:
            done = [p for p in pending if p[0].fut.done()]
            if done:
                for p in done:
                    pending.remove(p)
                    settle(p)
                continue
            if len(pending) <= limit:
                return
            _futures_wait([p[0].fut for p in pending], return_when=FIRST_COMPLETED)

    try:
        if key:
            s = db.get_series(key)
            if not s:
                raise SystemExit(f"no tracked series matching {key!r}")
            targets = [s]
        else:
            targets = [s for s in db.list_series() if s["enabled"]]
        _emit({"event": "start", "stage": stage, "series": len(targets),
               "dry_run": dry_run, "range": spans or None})

        touched: list[int] = []
        for s in targets:
            slug = _dir_slug(s)
            prov = providers.get(s["provider"])
            bdir = bundle.bundle_dir(cfg, s)
            if refresh_first and not prov.browser_only:
                _refresh_one(cfg, db, s)
            ctx = _ctx(cfg, db, prov, db.series_by_id(s["id"]), bdir)
            todo = (db.select(s["id"], spans) if explicit
                    else db.outstanding(s["id"], stage))
            if prov.browser_only and not explicit:
                # nothing here can fetch a page: do what the browser has brought
                held = [c for c in todo if c["status"] in ("fetched", "parsed")
                        or (c["raw_path"] and os.path.exists(c["raw_path"]))]
                if len(held) < len(todo):
                    log(f"{s['title']}: {len(todo) - len(held)} chapter(s) not fetched "
                        f"yet: `webnovel-audio grab --scope {slug}` brings them")
                todo = held
            if limit:
                todo = todo[:limit]
            # the series' real counts, taken after any chapter-list refresh, so a
            # UI showing older numbers can resync before it starts applying deltas
            chs = db.chapters(s["id"])
            _emit({"event": "series", "slug": slug, "title": s["title"],
                   "pending": len(todo),
                   "counts": {"rendered": sum(c["status"] == "rendered" for c in chs),
                              "errors": sum(c["status"] == "error" for c in chs),
                              "pending": len(db.pending(s["id"]))}})
            if not todo:
                continue
            touched.append(s["id"])
            log(f"\n{s['title']}: {len(todo)} chapter(s) to {stage.rstrip('ed')}"
                f"{' (explicit range)' if explicit else ''}")
            scfg = _series_cfg(cfg, slug, bdir)
            vol_map = db.volume_map(s["id"])
            for c in todo:
                num = c["ord"] + 1
                if dry_run:
                    log(f"  would {stage.rstrip('ed')} #{num} {c['title']}")
                    _emit({"event": "chapter", "slug": slug, "number": num,
                           "title": c["title"], "result": "would-run", "stage": stage})
                    res.skipped += 1
                    continue
                if stage == "rendered" and not checked:
                    pipeline.preflight(cfg, backend)
                    checked = True
                # Claimed until it is settled, mastering included. An explicit
                # range works on its chapters regardless; a declarative run
                # leaves one that another run is on, or finished since this run
                # made its list.
                if pools.claim_chapter(cfg, c["id"]):
                    claimed.add(c["id"])
                elif not explicit:
                    elsewhere(c, slug, num, "being done by another run")
                    continue
                if not explicit:
                    fresh = db.con.execute("SELECT * FROM chapters WHERE id=?",
                                           (c["id"],)).fetchone()
                    if fresh is None or reached(c["id"]):
                        elsewhere(c, slug, num, "done by another run")
                        continue
                    c = fresh
                _emit({"event": "chapter_begin", "slug": slug, "number": num,
                       "title": c["title"], "stage": stage})
                t0 = time.time()
                try:
                    log(f"  #{num} {c['title']}")
                    r = _advance(cfg, db, prov, ctx, scfg, bdir, c, upto=stage,
                                 force=explicit, backend=backend, series_row=s,
                                 vol_map=vol_map, master_pool=pool,
                                 skip_unchanged=not force_render, hold=hold,
                                 recheck=None if explicit else (lambda ch: reached(ch["id"])))
                    if isinstance(r, _Deferred):
                        pending.append((r, slug, num, t0))
                        drain(limit=jobs)          # the next chapter synthesizes meanwhile
                    else:
                        finish_ok(c, slug, num, t0, r)
                except _DoneElsewhere:
                    elsewhere(c, slug, num, "done by another run")
                except pools.PoolBusy:
                    unclaim(c["id"])
                    raise                          # --no-wait: stop the run, not just this chapter
                except providers.BrowserOnly:
                    needs_browser_(c, slug, num)
                except Exception as exc:  # noqa: BLE001 - keep the batch going
                    finish_err(c, slug, num, exc)
        drain()
        for slug, nums in browser_wanted.items():
            log(f"{slug}: {len(nums)} chapter(s) need the browser: "
                f"`webnovel-audio {_VERB[stage]} --target {slug} --range "
                f"{compact_range(nums)}` opens it")
        if not dry_run:
            from . import episodes
            for row in filter(None, (db.series_by_id(k) for k in touched)):
                bundle.sync_bundle(cfg, db, row)
                if stage == "rendered":
                    try:
                        r = episodes.build(cfg, db, row, log=log)
                    except (SystemExit, OSError, subprocess.CalledProcessError) as exc:
                        log(f"    ! episodes for {row['slug']}: {exc}")
                    else:
                        if r["built"] or r["removed"]:
                            _emit({"event": "episodes", **r})
        _emit({"event": "done", "stage": stage, "done": res.rendered,
               "errors": res.errors, "skipped": res.skipped})
        return res
    except DependencyMissing as exc:
        # the environment, not a chapter: finish what is already mastering so it is
        # not stranded, mark nothing, and stop with the message
        try:
            drain()
        except DependencyMissing:
            pass
        _emit({"event": "abort", "stage": stage, "reason": str(exc)})
        raise
    except pools.PoolBusy:
        drain()                  # what is already mastering is finished and recorded
        raise
    finally:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        for cid in list(claimed):
            unclaim(cid)
        db.close()


def run_sync(cfg: Config, key: str | None = None, *, limit: int | None = None,
             dry_run: bool = False, backend: str = "kokoro", refresh_first: bool = True,
             wait: bool = True, log=print, emit=None) -> SyncResult:
    """The daily driver: refresh chapter lists, then render everything outstanding."""
    return run_stage(cfg, "rendered", key, limit=limit, backend=backend,
                     dry_run=dry_run, refresh_first=refresh_first, wait=wait,
                     log=log, emit=emit)


# Seconds of wall time per second of rendered audio — only the fallback for a
# series with nothing timed yet. Once `chapters.render_started_at`/`_ended_at`
# has >= MIN_COST_SAMPLES rows the ratio is measured from those instead, so the
# estimate tracks this machine, this config and this series.
#
# The first seed here was 0.40, from a single 223 s chapter rendered cold. That
# turned out ~2x pessimistic: Kokoro's model load is a fixed cost that a short
# chapter can't amortise. Measured over 13 real chapters (2.4 h of audio) the
# steady-state ratio is 0.200, range 0.193-0.233. Kept slightly above the
# measurement so a fresh series over-estimates rather than under-estimates —
# being told a job is shorter than it is, is the worse failure.
RENDER_COST_RATIO = 0.25
MIN_COST_SAMPLES = 3            # below this, the median is too noisy to trust
_FALLBACK_CHAPTER_SECONDS = 900.0        # ~15 min, if we've never rendered any


def estimate_render(cfg: Config, key: str | None = None, *,
                    limit: int | None = None) -> dict:
    """How much work an implicit-range render/sync is about to do.

    Duration is predicted from the median of what this series has already
    rendered — series differ a lot in chapter length — falling back to a global
    guess for a series with nothing rendered yet.
    """
    import statistics

    db = _db(cfg)
    try:
        rows = ([db.get_series(key)] if key
                else [s for s in db.list_series() if s["enabled"]])
        per_series, total_ch, total_s = [], 0, 0.0
        for s in filter(None, rows):
            todo = db.outstanding(s["id"], "rendered", limit)
            if not todo:
                continue
            known = [c["duration_s"] for c in db.chapters(s["id"])
                     if c["status"] == "rendered" and c["duration_s"]]
            per_ch = statistics.median(known) if known else _FALLBACK_CHAPTER_SECONDS
            timed = db.render_samples(s["id"])
            if len(timed) >= MIN_COST_SAMPLES:
                ratio = statistics.median(w / a for a, w in timed if a > 0)
            else:
                ratio = RENDER_COST_RATIO
            secs = len(todo) * per_ch * ratio
            per_series.append({"slug": _dir_slug(s), "title": s["title"],
                               "chapters": len(todo), "seconds": secs,
                               "from_samples": len(known),
                               "cost_ratio": round(ratio, 3),
                               "timed_samples": len(timed)})
            total_ch += len(todo)
            total_s += secs
        return {"chapters": total_ch, "seconds": total_s, "series": per_series}
    finally:
        db.close()


def human_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"

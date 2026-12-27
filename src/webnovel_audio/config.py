from __future__ import annotations

import copy
import os
import tomllib
from dataclasses import dataclass, field, fields

#: The repo checkout this package was installed from, used to anchor the
#: relative paths in `General` below. `data/` is not packaged into the wheel
#: (pyproject ships only `src/webnovel_audio`), so those paths name files in
#: the checkout, and resolving them against the *working directory* means the
#: lexicon silently disappears whenever a command runs from somewhere else.
#:
#: That is not hypothetical: a sync run from another directory rendered 23
#: chapters of one series with no base lexicon at all, saying "ky" for every
#: `qi`, and the only trace was an empty `base_lexicon_sha256` in the
#: manifest. See `resolve_data_path`.
_CHECKOUT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def resolve_data_path(path: str) -> str:
    """Absolute location of one of the repo-relative paths in `General`.

    Tries the working directory first, so an explicit relative path still
    means what the caller typed, then falls back to the checkout. Returns ""
    for an empty setting -- that means "disabled", which is different from
    "configured but missing" and must not be conflated with it.

    The path is returned whether or not it exists: existence is the caller's
    business, and a caller that treats "missing" as "disabled" is exactly the
    bug this function was written for.
    """
    path = os.path.expanduser(path or "")
    if not path:
        return ""
    if os.path.isabs(path):
        return path
    if os.path.exists(path):
        return os.path.abspath(path)
    return os.path.join(_CHECKOUT_ROOT, path)


@dataclass
class General:
    lexicon: str = ""                       # optional shared pronunciation CSV
    lexicon_dir: str = "data/lexicons"      # <series-slug>.csv here is picked up by `sync`
    base_lexicon: str = "data/lexicons/_base.csv"  # always-on respellings; per-series entries win
    series_config_dir: str = "data/series"  # <series-slug>.toml overlays the base config
    tagger: str = ""                        # spaCy model for POS rules; "" = the default model
    cache_dir: str = ".cache/segments"
    models_dir: str = os.path.expanduser("~/.cache/webnovel-audio")
    speak_title: bool = True
    speak_series: bool = True    # prefix the chapter announcement with the series title
    speak_chapter_title: bool = True   # False: announce only the series (the text opens with its own chapter title)
    spoken_title: str = ""       # what is said for the series title; "" = the title as the source gives it


@dataclass
class Voices:
    # Fallback voices used when [cast] does not name a speaker.
    narrator: str = "am_michael"
    thought: str = "bm_george"
    dialogue_default: str = "am_michael"
    system_ui: str = "af_kore"
    machine: str = ""               # `machine` style (see Synth.machine_marker); "" = system_ui


@dataclass
class Cast:
    protagonist: str = ""            # POV character; catches untagged first-person lines
    narrator: str = ""              # overrides voices.narrator when set
    default: str = ""               # voice for dialogue whose speaker isn't mapped
    voices: dict = field(default_factory=dict)   # character name -> Kokoro voice id
    seed_chapters: int = 5           # `series add` samples this many chapters to seed
                                      # a per-series [cast.voices] starter; 0 disables it
    # voices never picked automatically: not for suggested cast, not for chat
    # handles. A voice named explicitly anywhere is still used.
    avoid_voices: list = field(default_factory=list)


@dataclass
class Chat:
    """Livestream 'chat' overlay: [Handle (Location): message] lines."""
    speak_username: str = "first"    # always | first | never (first time per chapter)
    speak_location: bool = False
    dampen_caps: bool = True         # "SO SCIFI" -> "So Scifi"
    earcon: bool = True              # short blip before each run of chat lines
    rate: float = 1.10               # chat reads a little quicker than prose
    voices: list = field(default_factory=lambda: [
        "af_nicole", "am_eric", "bf_lily", "am_liam", "af_river", "bm_daniel",
        "af_alloy", "am_fenrir", "bf_isabella", "am_onyx", "af_aoede", "bm_fable",
    ])
    voices_by_user: dict = field(default_factory=dict)   # handle -> pinned voice id


@dataclass
class Synth:
    backend: str = "kokoro"
    speed: float = 1.0
    sample_rate: int = 24000
    system_rate: float = 1.06        # LitRPG status boxes read a touch faster
    thought_threshold: float = 0.6   # italic char coverage to call a sentence "thought"
    # Delimiter an author wraps a machine voice in (an AI, a system talking in
    # the MC's head): `//Awaiting input…//`. Text between a pair -- inline, or
    # a run of paragraphs -- is read as style `machine`. "" = off; set it per
    # series, since the same characters mean nothing special elsewhere.
    machine_marker: str = ""
    machine_rate: float = 1.0


@dataclass
class Pauses:
    sentence_ms: int = 260
    paragraph_ms: int = 380
    scene_break_ms: int = 1100
    dialogue_ms: int = 240
    chat_ms: int = 200               # between consecutive chat messages
    ellipsis_extra_ms: int = 220
    lead_ms: int = 1000        # settling silence before the first word
    tail_ms: int = 900


@dataclass
class Library:
    library_dir: str = "library"
    state_db: str = "~/.local/state/webnovel-audio/state.db"


@dataclass
class Serve:
    host: str = "0.0.0.0"
    port: int = 8080
    base_url: str = ""              # override the auto-detected http://<lan-ip>:<port>
    # This machine's Tailscale address, e.g. "http://host.tailnet.ts.net:8080".
    # `serve` prints a second QR code for it at startup.
    tailnet_url: str = ""
    # Temporary: 301 every feed requested on any other host to `tailnet_url`.
    # Podcast apps (AntennaPod) rewrite a subscription's stored URL on a
    # permanent redirect, which is how an existing one is moved. Turn it off
    # again once the phone has refreshed.
    redirect_to_tailnet: bool = False
    # One line per request (feeds, the index, redirects; audio and cover fetches
    # once per client per 10 minutes), in a rotating file capped near 4 MB.
    # "" turns it off.
    access_log: str = "~/.local/state/webnovel-audio/access.log"
    qr: bool = True                # print a scannable QR of the URL on startup


@dataclass
class Feed:
    """How a series' podcast feed is cut into episodes.

    `chapters_per_episode` > 1 joins that many consecutive rendered chapters into
    one episode file (no re-encode, chapter marks inside), for series whose
    chapters are only a few minutes long. A fixed count, not a target length:
    an episode's identity must never change once published, and lengths shift
    whenever a chapter is re-rendered. Episodes never cross a volume boundary.
    """
    chapters_per_episode: int = 1
    # the last, not-yet-full episode is held back until its newest chapter is
    # this old (a finished series, or one on hiatus, still gets its tail)
    partial_after_days: int = 7
    # a library number before each episode title ("039 · Viola"): "auto" only
    # when the title carries no number of its own, "always", or "never". Keeps
    # untitled runs placeable, and title sort in order.
    number_titles: str = "auto"


@dataclass
class Book:
    bitrate: str = "64k"           # AAC bitrate for .m4b packaging


@dataclass
class Audio:
    opus_bitrate: str = "32k"
    loudness_i: float = -16.0
    loudness_tp: float = -1.0
    loudness_lra: float = 11.0
    dsp: bool = True                 # apply per-voice/style effect chains ([dsp.*])
    # "fast": one gain + peak limiter to the target loudness (~5x quicker, within
    # ~0.4 LU of loudnorm). "loudnorm": ffmpeg's two-pass loudnorm filter.
    mastering: str = "fast"
    # chapters mastered at once while the next one synthesizes (each ffmpeg is
    # single-threaded; the synth uses the rest of the cores). 1 = no overlap.
    master_jobs: int = 3


# Effect chains applied after synthesis, keyed by speaker name, voice id, or style
# (narration | thought | dialogue | system | machine | heading). More specific keys
# win per field: speaker -> voice -> style. Fields: gain_db, semitones, hp_hz, lp_hz,
# tilt_db, robot_hz/robot_mix, ring_hz/ring_mix. The defaults below ship built in.
_DSP_DEFAULTS: dict[str, dict] = {
    "thought": {"gain_db": -1.5, "hp_hz": 115.0, "lp_hz": 3600.0},
    # the System: a vocoder robot, mostly intelligible (robot_mix well under the
    # `machine` style's 0.85, little ring-mod grit)
    "system": {"robot_hz": 130.0, "robot_mix": 0.45, "ring_hz": 55.0, "ring_mix": 0.08,
               "hp_hz": 150.0, "lp_hz": 6000.0, "tilt_db": 0.5},
    "chat": {"gain_db": -3.0, "hp_hz": 300.0, "lp_hz": 3400.0, "tilt_db": 1.0},
    # monotone vocoder robot, a little ring-mod grit, band-limited like a speaker
    "machine": {"robot_hz": 110.0, "robot_mix": 0.85, "ring_hz": 55.0, "ring_mix": 0.25,
                "hp_hz": 180.0, "lp_hz": 5000.0, "tilt_db": 1.0},
}


def _build(dc, data: dict | None):
    names = {f.name for f in fields(dc)}
    return dc(**{k: v for k, v in (data or {}).items() if k in names})


_CORE_SECTIONS = {"general", "voices", "cast", "chat", "synth", "pauses", "audio",
                  "library", "serve", "book", "feed", "dsp", "metadata"}


def _provider_sections(data: dict) -> dict:
    """Every other top-level table belongs to a content provider, keyed by
    the provider's name. Core never reads inside them."""
    out = {}
    for name, table in data.items():
        if name in _CORE_SECTIONS or not isinstance(table, dict):
            continue
        stale = sorted({"library_dir", "state_db"} & set(table))
        if stale:
            raise SystemExit(f"config: {', '.join(stale)} now belong under [library], "
                             f"not [{name}]")
        out[name] = dict(table)
    return out


def _merge_dsp(user: dict | None) -> dict:
    out = {k: dict(v) for k, v in _DSP_DEFAULTS.items()}
    for key, spec in (user or {}).items():
        out.setdefault(key, {}).update(spec)
    return out


#: The lead-character voice sets. The `[voices]` table is the male-lead set (narrator
#: and thoughts in a female voice, dialogue default male); `[voices.female_lead]` is its
#: inversion. Both are pinned into a series at `series add`; these are the built-in
#: values for the second set when config.toml does not give one.
LEADS = ("male", "female")
_FEMALE_LEAD_DEFAULTS = {"narrator": "am_michael", "thought": "am_adam",
                         "dialogue_default": "af_nova", "cast_default": "af_nova"}


@dataclass
class Config:
    general: General = field(default_factory=General)
    voices: Voices = field(default_factory=Voices)
    cast: Cast = field(default_factory=Cast)
    chat: Chat = field(default_factory=Chat)
    synth: Synth = field(default_factory=Synth)
    pauses: Pauses = field(default_factory=Pauses)
    audio: Audio = field(default_factory=Audio)
    library: Library = field(default_factory=Library)
    serve: Serve = field(default_factory=Serve)
    book: Book = field(default_factory=Book)
    feed: Feed = field(default_factory=Feed)
    dsp: dict = field(default_factory=lambda: _merge_dsp(None))
    female_lead: dict = field(default_factory=dict)   # [voices.female_lead] overrides
    metadata: dict = field(default_factory=dict)
    providers: dict = field(default_factory=dict)   # [<provider name>] tables

    def lead_voices(self, lead: str = "male") -> tuple[Voices, str]:
        """(voices, default dialogue voice) for a male- or female-lead series.

        The male set is `[voices]` + `[cast] default` as written. The female set is
        that with `[voices.female_lead]` laid over it, or the built-in inversion."""
        if lead != "female":
            return self.voices, self.cast.default or self.voices.dialogue_default
        over = {**_FEMALE_LEAD_DEFAULTS, **self.female_lead}
        names = {f.name for f in fields(Voices)}
        v = copy.deepcopy(self.voices)
        for k, val in over.items():
            if k in names:
                setattr(v, k, val)
        return v, over.get("cast_default") or v.dialogue_default

    def overlay(self, path: str | None) -> "Config":
        """Return a copy of this config with the TOML at `path` merged over it.

        Per-series `data/series/<slug>.toml` uses this: only the keys present in
        the overlay change; a `[cast.voices]` / `[chat.voices]` in the overlay
        replaces that table wholesale, `[dsp.*]` merges per key.
        """
        if not path or not os.path.exists(path):
            return self
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
        c = copy.deepcopy(self)
        for name, sub in (("general", c.general), ("voices", c.voices), ("cast", c.cast),
                          ("chat", c.chat), ("synth", c.synth), ("pauses", c.pauses),
                          ("audio", c.audio), ("library", c.library),
                          ("serve", c.serve), ("book", c.book), ("feed", c.feed)):
            allowed = {f.name for f in fields(sub)}
            for k, v in (data.get(name) or {}).items():
                if k in allowed:
                    setattr(sub, k, v)
        for key, spec in (data.get("dsp") or {}).items():
            c.dsp.setdefault(key, {}).update(spec)
        c.metadata = {**c.metadata, **(data.get("metadata") or {})}
        for name, table in _provider_sections(data).items():
            c.providers.setdefault(name, {}).update(table)
        return c

    @classmethod
    def load(cls, path: str | None) -> "Config":
        if not path or not os.path.exists(path):
            return cls()
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
        audio = _build(Audio, data.get("audio"))
        if data.get("audio", {}).get("thought_dsp") is not None:  # back-compat alias
            audio.dsp = bool(data["audio"]["thought_dsp"])
        library = _build(Library, data.get("library"))
        # a relative library_dir means "next to this config", not "next to wherever the
        # process happened to start": the UI launched from a menu starts in $HOME and
        # put a new series in ~/library, away from the rest.
        if library.library_dir and not os.path.isabs(os.path.expanduser(library.library_dir)):
            library.library_dir = os.path.join(
                os.path.dirname(os.path.abspath(path)), library.library_dir)
        return cls(
            general=_build(General, data.get("general")),
            voices=_build(Voices, data.get("voices")),
            cast=_build(Cast, data.get("cast")),
            chat=_build(Chat, data.get("chat")),
            synth=_build(Synth, data.get("synth")),
            pauses=_build(Pauses, data.get("pauses")),
            audio=audio,
            library=library,
            serve=_build(Serve, data.get("serve")),
            book=_build(Book, data.get("book")),
            feed=_build(Feed, data.get("feed")),
            dsp=_merge_dsp(data.get("dsp")),
            female_lead=dict((data.get("voices") or {}).get("female_lead") or {}),
            metadata=data.get("metadata", {}) or {},
            providers=_provider_sections(data),
        )

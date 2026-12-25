# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backdrop screen + speaker driver (scaffold): hub-held state, kiosk pages poll it.

Backdrop devices are browsers pointed at /screen/{id}; this driver owns the
theme/text/audio-bed state they render. Per-process memory is enough for one
uvicorn worker; persistence arrives with the live bring-up.
"""

import time

from .base import Driver, DriverResult

SCREEN_STATE = {}

DEFAULT_VOLUME = 100  # bed level when play omits volume (pages seed from the assigned default set; this covers headless callers)
MAX_TEXT_TTL_S = 3600  # timed text auto-clears after at most an hour
# One-shot synthesized sound effects (live-stream / gaming vocabulary),
# played by the kiosk page on top of whatever bed is running.
FX = (
    "stinger", "ding", "pop", "coin", "levelup", "powerup", "whoosh",
    "error", "success", "applause", "laser", "unlock", "alert", "blip",
)

THEMES = (
    "live", "work", "focus", "warm", "candle",  # originals
    "sunset", "ocean", "slate", "rose",
)  # curated kiosk backdrops (screen.html THEME_BG renders these; other
# strings fall back to the default look, so themes stay free text)

TRACKS = (
    "piano", "eurobeat", "dance", "synthwave", "ocean", "space", "lofi", "chiptune",
)  # kiosk audio beds (screen.html startBed renders these; unknown or legacy
# names fall back to piano, so tracks stay free text)

ANIMATIONS = (
    "fireplace", "fishtank",  # originals
    "underwater",  # deep reef, many unique fish
    "starfield", "nebula", "galaxy",  # Scotty Photon space set (Hubble/JWST/Spitzer vibes)
    "code", "arcade", "gears", "dice",  # task scenes: programming, gaming, crafting/gunpla, D&D
    "puzzle", "bistro", "tailor", "unbox", "aperture", "circuit",  # puzzle, food, sewing/cosplay, unboxing, camera, tech news
    "photons",  # Scotty Photon signature: particle/wave stream
    "christmastree", "sleigh", "snowman",  # holiday set
)  # looping kiosk scenes (own layer)

FONTS = (
    "system", "serif", "mono", "condensed", "rounded", "display", "hand",
)  # curated kiosk caption faces (screen.html FONT_STACKS renders these;
# unknown names are rejected, so a caption never silently changes face)

SIZES = ("xs", "small", "medium", "large", "xl", "xxl", "xxxl")  # caption size presets
# (screen.html SIZE_VW renders these; medium keeps today's 4vw look)

MAX_OUTLINE_PX = 12  # caption outline width ceiling (0 = off)

TEXT_STYLE_KEYS = ("font", "size", "bold", "italic", "color", "outline")


def check_text_style(style):
    """Validate a text_style patch. Returns (clean, None) or (None, error).

    Shared by the driver push path and the default-set save gate, so both
    agree on what a caption pen may hold. An outline of null means off.
    """
    if not isinstance(style, dict):
        return None, f"text_style must be an object or null: {style!r}"
    for key in style:
        if key not in TEXT_STYLE_KEYS:
            return None, f"unknown text_style key {key!r} (want one of {list(TEXT_STYLE_KEYS)})"
    clean = {}
    if "font" in style:
        if style["font"] not in FONTS:
            return None, f"font must be one of {list(FONTS)}: {style['font']!r}"
        clean["font"] = style["font"]
    if "size" in style:
        if style["size"] not in SIZES:
            return None, f"size must be one of {list(SIZES)}: {style['size']!r}"
        clean["size"] = style["size"]
    for key in ("bold", "italic"):
        if key in style:
            if not isinstance(style[key], bool):
                return None, f"{key} must be true|false: {style[key]!r}"
            clean[key] = style[key]
    if "color" in style:
        if not isinstance(style["color"], str) or not style["color"]:
            return None, f"color must be a css color string: {style['color']!r}"
        clean["color"] = style["color"]
    if "outline" in style:
        outline = style["outline"]
        if outline is None:
            clean["outline"] = None  # explicit off inside a patch
        elif (
            not isinstance(outline, dict)
            or not isinstance(outline.get("color"), str)
            or not outline["color"]
            or isinstance(outline.get("width"), bool)
            or not isinstance(outline.get("width"), int)
            or not 0 <= outline["width"] <= MAX_OUTLINE_PX
        ):
            return None, f'outline needs {{"color": css, "width": 0..{MAX_OUTLINE_PX}}} or null'
        else:
            clean["outline"] = {"color": outline["color"], "width": outline["width"]}
    return clean, None


def screen_state(screen_id):
    """Current scaffold state for one screen (empty dict when untouched).

    A timed text whose seconds have run out is cleared here, so every
    reader (kiosk feed, bench state) sees it vanish on its next poll.
    """
    state = SCREEN_STATE.get(screen_id)
    if not state:
        return {}
    expires = state.get("text_expires_at")
    if expires is not None and time.monotonic() >= expires:
        state.pop("text", None)
        state.pop("text_expires_at", None)
        # A theme/animation pushed in the same breath as timed text is
        # part of that card: it leaves with the text instead of running
        # on alone. Looks pushed on their own never get the marker. A
        # text_style pushed with the card leaves the same way; the sticky
        # pen underneath (pushed on its own) survives.
        if state.pop("theme_timed", False):
            state.pop("theme", None)
            state.pop("animation", None)
        if state.pop("style_timed", False):
            state.pop("text_style", None)
    return dict(state)


class ScreenDriver(Driver):
    """One backdrop screen. Commands: {theme?, text?, wash?, animation?, text_style?} or {audio, track?, volume?}.

    Wash is {"color": css, "opacity": 0..1} (tints the kiosk behind the
    caption) or null to clear it back off. Volume is 0..100 (play defaults
    to 100, replays the last level when omitted). No loudness cap: the bed
    synth runs quiet even at 100%.
    """

    def __init__(self, driver_id, screen=None):
        super().__init__(driver_id)
        self.screen = screen or driver_id

    def capabilities(self):
        return {
            "family": "screen",
            "transport": "hub-state",
            "commands": ["push", "audio", "state"],
            "note": "scaffold: kiosk page polls GET /api/screens/{id}/state",
        }

    def get_state(self):
        return DriverResult(ok=True, state={"screen": self.screen, **screen_state(self.screen)})

    def apply(self, command):
        if not isinstance(command, dict):
            return DriverResult(ok=False, error="command must be an object")
        state = screen_state(self.screen)
        if "fx" in command:
            name = command["fx"]
            if name not in FX:
                return DriverResult(ok=False, error=f"fx must be one of {list(FX)}: {name!r}")
            volume = command.get("volume", state.get("volume", DEFAULT_VOLUME))
            if isinstance(volume, bool) or not isinstance(volume, int) or not 0 <= volume <= 100:
                return DriverResult(ok=False, error=f"fx volume must be a whole number 0..100: {volume!r}")
            seq = (state.get("fx") or {}).get("seq", 0) + 1
            state["fx"] = {"name": name, "seq": seq, "volume": volume}
            SCREEN_STATE[self.screen] = state
            return DriverResult(ok=True, state={"screen": self.screen, **state})
        if "audio" in command:
            action = command["audio"]
            if action not in ("play", "stop"):
                return DriverResult(ok=False, error='audio needs "play"|"stop"')
            state["audio"] = action
            if action == "play":
                state["track"] = command.get("track", state.get("track", "piano"))
                volume = command.get("volume", state.get("volume", DEFAULT_VOLUME))
                if (
                    isinstance(volume, bool)
                    or not isinstance(volume, (int, float))
                    or not float(volume).is_integer()
                ):
                    return DriverResult(ok=False, error=f"volume must be a whole number 0..100: {volume!r}")
                volume = int(volume)
                if not 0 <= volume <= 100:
                    return DriverResult(ok=False, error=f"volume out of range 0..100: {volume}")
                state["volume"] = volume
            else:
                state.pop("track", None)
        else:
            ttl = command.get("text_ttl_s")
            if ttl is not None:
                if isinstance(ttl, bool) or not isinstance(ttl, int) or not 0 <= ttl <= MAX_TEXT_TTL_S:
                    return DriverResult(
                        ok=False, error=f"text_ttl_s must be a whole number 0..{MAX_TEXT_TTL_S}: {ttl!r}"
                    )
                if "text" not in command:
                    return DriverResult(ok=False, error="text_ttl_s needs a text to time")
            if "theme" in command:
                if command["theme"] == "":
                    state.pop("theme", None)  # empty theme = clear (Default look)
                else:
                    state["theme"] = command["theme"]
                if not ttl:
                    # A standalone theme push is not part of any timed card.
                    state.pop("theme_timed", None)
            if "animation" in command:
                anim = command["animation"]
                if anim == "":
                    state.pop("animation", None)  # empty animation = clear
                elif anim in ANIMATIONS:
                    state["animation"] = anim
                else:
                    return DriverResult(
                        ok=False, error=f"animation must be one of {list(ANIMATIONS)} or empty: {anim!r}"
                    )
                if not ttl:
                    state.pop("theme_timed", None)
            if "text" in command:
                state["text"] = command["text"]
                if ttl:
                    state["text_expires_at"] = time.monotonic() + ttl
                    if "theme" in command or "animation" in command:
                        state["theme_timed"] = True
                    else:
                        state.pop("theme_timed", None)
                    if "text_style" in command:
                        state["style_timed"] = True
                    else:
                        state.pop("style_timed", None)
                else:
                    state.pop("text_expires_at", None)
                    state.pop("theme_timed", None)
                    state.pop("style_timed", None)
            if "text_style" in command:
                patch = command["text_style"]
                if patch is None:
                    state.pop("text_style", None)  # null style = clear the pen
                else:
                    clean, error = check_text_style(patch)
                    if error:
                        return DriverResult(ok=False, error=error)
                    merged = dict(state.get("text_style") or {})
                    for key, value in clean.items():
                        if key == "outline" and value is None:
                            merged.pop("outline", None)
                        else:
                            merged[key] = value
                    if merged:
                        state["text_style"] = merged
                    else:
                        state.pop("text_style", None)
                if not ttl:
                    # A standalone style push is not part of any timed card.
                    state.pop("style_timed", None)
            if "wash" in command:
                wash = command["wash"]
                if wash is None:
                    state.pop("wash", None)
                elif (
                    not isinstance(wash, dict)
                    or not isinstance(wash.get("color"), str)
                    or not wash["color"]
                    or isinstance(wash.get("opacity"), bool)
                    or not isinstance(wash.get("opacity"), (int, float))
                    or not 0 <= wash["opacity"] <= 1
                ):
                    return DriverResult(ok=False, error='wash needs {"color": css, "opacity": 0..1}')
                else:
                    state["wash"] = {"color": wash["color"], "opacity": wash["opacity"]}
            if (
                "theme" not in command
                and "text" not in command
                and "wash" not in command
                and "animation" not in command
                and "text_style" not in command
            ):
                return DriverResult(
                    ok=False, error="push needs theme, text, wash, animation, and/or text_style"
                )
        SCREEN_STATE[self.screen] = state
        return DriverResult(ok=True, state={"screen": self.screen, **state})

    def safe_stop(self):
        """Stop the audio bed. Theme and volume stay (replay resumes the level)."""
        state = screen_state(self.screen)
        state["audio"] = "stop"
        state.pop("track", None)
        SCREEN_STATE[self.screen] = state
        return DriverResult(ok=True, state={"screen": self.screen, **state})

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for the screens scaffold (in-memory state, no sockets)."""

import pytest

from app.drivers.screen import SCREEN_STATE, ScreenDriver
from app.modules.screens import ScreensModule


@pytest.fixture(autouse=True)
def clean_state():
    SCREEN_STATE.clear()
    yield
    SCREEN_STATE.clear()


@pytest.fixture()
def module():
    return ScreensModule("screens", {"back": ScreenDriver("screen-back", "back")})


@pytest.mark.unit
def test_push_roundtrip(module):
    result = module.push("back", theme="stream_starting", text="Hello")
    assert result.ok is True
    assert result.state == {"screen": "back", "theme": "stream_starting", "text": "Hello"}
    assert module.drivers["back"].get_state().state["text"] == "Hello"


@pytest.mark.unit
def test_push_needs_content(module):
    assert module.push("back").ok is False


@pytest.mark.unit
def test_audio_transport(module):
    played = module.audio("back", "play", track="lofi")
    assert played.ok is True
    assert played.state["track"] == "lofi"
    stopped = module.audio("back", "stop")
    assert stopped.state["audio"] == "stop"
    assert "track" not in stopped.state
    assert module.audio("back", "pause").ok is False


@pytest.mark.unit
def test_audio_volume_defaults_full(module):
    """Omitted volume falls back to 100 (pages seed from the default set)."""
    played = module.audio("back", "play", track="lofi")
    assert played.ok is True
    assert played.state["volume"] == 100


@pytest.mark.unit
def test_audio_explicit_volume_full_range_at_driver(module):
    """The driver takes any 0..100 level; audio is uncapped."""
    assert module.audio("back", "play", volume=20).state["volume"] == 20
    assert module.audio("back", "play", volume=100).state["volume"] == 100
    replay = module.audio("back", "play")
    assert replay.state["volume"] == 100  # omitted volume replays the last level


@pytest.mark.unit
def test_audio_rejects_bad_volume(module):
    for bad in ("loud", 101, -1, True, 12.5):
        assert module.audio("back", "play", volume=bad).ok is False


@pytest.mark.unit
def test_audio_stop_keeps_volume(module):
    module.audio("back", "play", volume=15)
    stopped = module.audio("back", "stop")
    assert stopped.state["audio"] == "stop"
    assert stopped.state["volume"] == 15
    assert "track" not in stopped.state


@pytest.mark.unit
def test_safe_stop_keeps_theme(module):
    module.push("back", theme="work")
    module.audio("back", "play")
    stopped = module.drivers["back"].safe_stop()
    assert stopped.state == {"screen": "back", "theme": "work", "audio": "stop", "volume": 100}


@pytest.mark.unit
def test_apply_mapping_unknown_screen(module):
    results = module.apply_mapping({"back": {"theme": "live"}, "nope": {"theme": "x"}})
    assert results["back"].ok is True
    assert results["nope"].ok is False
    assert "nope" in results["nope"].error


@pytest.mark.unit
def test_push_empty_strings_clear_screen(module):
    """Empty theme/text is the explicit clear: theme goes, text blanks.

    The bench/control pages send this from their Clear button; before,
    empty inputs were dropped to null and the old look stayed forever.
    """
    module.push("back", theme="live", text="Hello")
    cleared = module.push("back", theme="", text="")
    assert cleared.ok is True
    assert "theme" not in cleared.state
    assert cleared.state["text"] == ""
    state = module.drivers["back"].get_state().state
    assert "theme" not in state
    assert state["text"] == ""


@pytest.mark.unit
def test_text_ttl_expires(module):
    """A timed text vanishes from state once its seconds run out."""
    pushed = module.push("back", text="Brief", text_ttl_s=60)
    assert pushed.ok is True
    assert pushed.state["text"] == "Brief"
    assert "text_expires_at" in pushed.state
    SCREEN_STATE["back"]["text_expires_at"] = 0.0  # long past (monotonic)
    state = module.drivers["back"].get_state().state
    assert "text" not in state
    assert "text_expires_at" not in state


@pytest.mark.unit
def test_animation_set_clear_and_validate(module):
    """Animations are their own layer: known names only, empty clears."""
    lit = module.drivers["back"].apply({"animation": "fireplace"})
    assert lit.ok is True
    assert lit.state["animation"] == "fireplace"
    tank = module.drivers["back"].apply({"animation": "fishtank"})
    assert tank.state["animation"] == "fishtank"
    assert module.drivers["back"].apply({"animation": "country"}).ok is False
    cleared = module.drivers["back"].apply({"animation": ""})
    assert cleared.ok is True
    assert "animation" not in cleared.state


@pytest.mark.unit
def test_new_animations_and_paired_song(module):
    """Space/reef/task scenes validate; a mapping track starts the bed."""
    for name in ("underwater", "starfield", "nebula", "galaxy", "code", "arcade", "gears", "dice",
                 "puzzle", "bistro", "tailor", "unbox", "aperture", "circuit", "photons",
                 "christmastree", "sleigh", "snowman"):
        result = module.push("back", animation=name)
        assert result.ok is True, name
        assert result.state["animation"] == name
    paired = module.apply_mapping({"back": {"animation": "nebula", "track": "space", "volume": 12}})
    assert paired["back"].ok is True
    assert paired["back"].state["audio"] == "play"
    assert paired["back"].state["track"] == "space"


@pytest.mark.unit
def test_audio_fx_one_shots(module):
    """FX stamp name+seq into state; unknown names and bad volumes fail."""
    first = module.fx("back", "coin", volume=40)
    assert first.ok is True
    assert first.state["fx"] == {"name": "coin", "seq": 1, "volume": 40}
    second = module.fx("back", "levelup")
    assert second.state["fx"]["seq"] == 2
    assert module.fx("back", "airhorn").ok is False
    assert module.fx("back", "coin", volume=101).ok is False
    via_map = module.apply_mapping({"back": {"animation": "galaxy", "fx": "stinger", "volume": 25}})
    assert via_map["back"].ok is True


@pytest.mark.unit
def test_animation_via_module_push_and_mapping(module):
    pushed = module.push("back", animation="fishtank")
    assert pushed.ok is True
    assert pushed.state["animation"] == "fishtank"
    results = module.apply_mapping({"back": {"animation": "fireplace"}})
    assert results["back"].state["animation"] == "fireplace"


@pytest.mark.unit
def test_timed_card_takes_animation_with_it(module):
    """A timed card's animation expires with its text, same as theme."""
    module.push("back", animation="fireplace", text="Brief", text_ttl_s=60)
    SCREEN_STATE["back"]["text_expires_at"] = 0.0
    state = module.drivers["back"].get_state().state
    assert "text" not in state
    assert "animation" not in state


@pytest.mark.unit
def test_text_ttl_takes_pushed_theme_with_it(module):
    """A timed card expires whole: text AND the theme pushed with it.

    Field report: the text vanished but the candle theme kept pulsing
    on an empty screen. A theme pushed in the same breath as timed
    text is part of the card; a theme pushed on its own is not.
    """
    module.push("back", theme="candle", text="Brief", text_ttl_s=60)
    SCREEN_STATE["back"]["text_expires_at"] = 0.0
    state = module.drivers["back"].get_state().state
    assert "text" not in state
    assert "theme" not in state


@pytest.mark.unit
def test_text_ttl_keeps_earlier_theme(module):
    """Timed text alone never kills a theme that was already up."""
    module.push("back", theme="live")
    module.push("back", text="Brief", text_ttl_s=60)
    SCREEN_STATE["back"]["text_expires_at"] = 0.0
    state = module.drivers["back"].get_state().state
    assert "text" not in state
    assert state["theme"] == "live"


@pytest.mark.unit
def test_text_ttl_validation(module):
    assert module.push("back", text="x", text_ttl_s=-1).ok is False
    assert module.push("back", text="x", text_ttl_s="soon").ok is False
    assert module.push("back", text="x", text_ttl_s=True).ok is False
    assert module.push("back", text_ttl_s=30).ok is False  # ttl needs text
    sticky = module.push("back", text="Stay")
    assert "text_expires_at" not in sticky.state


@pytest.mark.unit
def test_wash_splash_and_clear(module):
    """Wash tints the kiosk behind the caption; null clears it back off."""
    splashed = module.drivers["back"].apply({"wash": {"color": "#2040ff", "opacity": 0.5}})
    assert splashed.ok is True
    assert splashed.state["wash"] == {"color": "#2040ff", "opacity": 0.5}
    assert module.drivers["back"].get_state().state["wash"] == {"color": "#2040ff", "opacity": 0.5}
    cleared = module.drivers["back"].apply({"wash": None})
    assert cleared.ok is True
    assert "wash" not in cleared.state
    assert "wash" not in module.drivers["back"].get_state().state


@pytest.mark.unit
def test_wash_rejects_bad_shape(module):
    assert module.drivers["back"].apply({"wash": "blue"}).ok is False
    assert module.drivers["back"].apply({"wash": {"color": "#fff", "opacity": 9}}).ok is False
    assert module.drivers["back"].apply({"wash": {}}).ok is False


@pytest.mark.unit
def test_apply_mapping_audio_only_keeps_visuals(module):
    """Stopping the bed through a mapping must not reset the backdrop.

    Field report: music kept playing because the only in-modality stop
    also pushed theme "default" onto the glass.
    """
    module.push("back", theme="warm", text="Show")
    module.audio("back", "play", track="lofi", volume=40)
    stopped = module.apply_mapping({"back": {"audio": "stop"}})
    assert stopped["back"].ok is True
    state = stopped["back"].state
    assert state["audio"] == "stop"
    assert "track" not in state
    assert state["theme"] == "warm"
    assert state["text"] == "Show"


@pytest.mark.unit
def test_apply_mapping_fx_only_keeps_visuals(module):
    """Firing an FX through a mapping leaves theme/animation alone."""
    module.push("back", theme="warm", animation="fireplace")
    fired = module.apply_mapping({"back": {"fx": "ding"}})
    assert fired["back"].ok is True
    state = fired["back"].state
    assert state["fx"]["name"] == "ding"
    assert state["fx"]["volume"] == 100  # omitted mapping volume falls back full
    assert state["theme"] == "warm"
    assert state["animation"] == "fireplace"


@pytest.mark.unit
def test_apply_mapping_fx_failure_is_loud(module):
    """A bad FX name through a mapping fails that screen (never silent)."""
    module.push("back", theme="warm")
    result = module.apply_mapping({"back": {"fx": "airhorn"}})
    assert result["back"].ok is False
    assert "fx must be one of" in result["back"].error
    assert SCREEN_STATE["back"]["theme"] == "warm"  # failed FX touches nothing


@pytest.mark.unit
def test_apply_mapping_empty_spec_is_noop(module):
    """A screen spec with no keys changes nothing (not a theme reset)."""
    module.push("back", theme="warm", text="Show")
    result = module.apply_mapping({"back": {}})
    assert result["back"].ok is True
    assert result["back"].state["theme"] == "warm"
    assert result["back"].state["text"] == "Show"


@pytest.mark.unit
def test_timed_card_expiry_keeps_audio(module):
    """Music outlives the card: a caption expiring never stops the bed."""
    module.push("back", theme="candle", text="Brief", text_ttl_s=60)
    module.audio("back", "play", track="piano", volume=40)
    SCREEN_STATE["back"]["text_expires_at"] = 0.0
    state = module.drivers["back"].get_state().state
    assert "text" not in state
    assert "theme" not in state
    assert state["audio"] == "play"
    assert state["track"] == "piano"


@pytest.mark.unit
def test_text_style_push_and_patch(module):
    """The caption pen pushes whole and patches per key (sticky pen)."""
    full = module.push(
        "back", text="Hello",
        text_style={"font": "serif", "size": "large", "bold": True, "italic": False,
                    "color": "#ff0000", "outline": {"color": "#000000", "width": 2}},
    )
    assert full.ok is True
    assert full.state["text_style"] == {
        "font": "serif", "size": "large", "bold": True, "italic": False,
        "color": "#ff0000", "outline": {"color": "#000000", "width": 2},
    }
    patched = module.push("back", text_style={"size": "xl", "bold": False})
    assert patched.ok is True
    assert patched.state["text_style"]["size"] == "xl"
    assert patched.state["text_style"]["bold"] is False
    assert patched.state["text_style"]["font"] == "serif"  # untouched keys stay
    assert patched.state["text_style"]["outline"] == {"color": "#000000", "width": 2}
    off = module.push("back", text_style={"outline": None})
    assert off.ok is True
    assert "outline" not in off.state["text_style"]
    assert off.state["text_style"]["font"] == "serif"


@pytest.mark.unit
def test_text_style_null_clears_the_pen(module):
    module.push("back", text_style={"font": "mono", "size": "small"})
    cleared = module.drivers["back"].apply({"text_style": None})
    assert cleared.ok is True
    assert "text_style" not in cleared.state


@pytest.mark.unit
def test_text_style_rejects_bad_values(module):
    driver = module.drivers["back"]
    assert driver.apply({"text_style": "serif"}).ok is False
    assert driver.apply({"text_style": {"font": "comic"}}).ok is False
    assert driver.apply({"text_style": {"size": "huge"}}).ok is False
    assert driver.apply({"text_style": {"bold": "yes"}}).ok is False
    assert driver.apply({"text_style": {"italic": 1}}).ok is False
    assert driver.apply({"text_style": {"color": ""}}).ok is False
    assert driver.apply({"text_style": {"color": 7}}).ok is False
    assert driver.apply({"text_style": {"shadow": True}}).ok is False
    assert driver.apply({"text_style": {"outline": "black"}}).ok is False
    assert driver.apply({"text_style": {"outline": {"color": "#000", "width": 13}}}).ok is False
    assert driver.apply({"text_style": {"outline": {"color": "", "width": 1}}}).ok is False
    assert driver.apply({"text_style": {"outline": {"color": "#000", "width": True}}}).ok is False
    assert "text_style" not in SCREEN_STATE.get("back", {})  # failed pushes touch nothing


@pytest.mark.unit
def test_text_style_sticky_across_text_clear(module):
    """Clearing the caption keeps the pen for the next text."""
    module.push("back", text="Hello", text_style={"font": "display", "size": "xl"})
    cleared = module.push("back", text="")
    assert cleared.ok is True
    assert cleared.state["text"] == ""
    assert cleared.state["text_style"] == {"font": "display", "size": "xl"}


@pytest.mark.unit
def test_timed_card_takes_pushed_style_with_it(module):
    """A style pushed with timed text expires with the card."""
    module.push("back", text="Brief", text_ttl_s=60,
                text_style={"font": "hand", "size": "large"})
    SCREEN_STATE["back"]["text_expires_at"] = 0.0
    state = module.drivers["back"].get_state().state
    assert "text" not in state
    assert "text_style" not in state


@pytest.mark.unit
def test_timed_text_keeps_sticky_style(module):
    """Timed text alone never kills a pen that was already up."""
    module.push("back", text_style={"font": "mono"})
    module.push("back", text="Brief", text_ttl_s=60)
    SCREEN_STATE["back"]["text_expires_at"] = 0.0
    state = module.drivers["back"].get_state().state
    assert "text" not in state
    assert state["text_style"] == {"font": "mono"}


@pytest.mark.unit
def test_apply_mapping_carries_text_style(module):
    """Modes/presets/shows/modalities pass the pen through the mapping."""
    results = module.apply_mapping(
        {"back": {"theme": "live", "text": "Show", "animation": "starfield",
                   "text_style": {"font": "rounded", "size": "small", "italic": True}}}
    )
    assert results["back"].ok is True
    assert results["back"].state["text_style"] == {
        "font": "rounded", "size": "small", "italic": True,
    }
    bad = module.apply_mapping({"back": {"text_style": {"font": "nope"}}})
    assert bad["back"].ok is False


@pytest.mark.unit
def test_text_style_big_sizes_and_outline_ceiling(module):
    """XXL/XXXL captions take a 12px outline; 13px is refused."""
    big = module.push(
        "back", text="Hello",
        text_style={"size": "xxxl", "outline": {"color": "#000000", "width": 12}},
    )
    assert big.ok is True
    assert big.state["text_style"]["size"] == "xxxl"
    assert big.state["text_style"]["outline"] == {"color": "#000000", "width": 12}
    assert module.push("back", text_style={"size": "xxl"}).state["text_style"]["size"] == "xxl"

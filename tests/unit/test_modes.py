# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for the modes engine: plan-then-apply across power/lights/OBS/screens."""

from pathlib import Path

import pytest

from app.config.loader import load_all
from app.core.safety import SafetyViolation
from app.drivers.base import DriverResult
from app.drivers.ir_usb_serial import IrLabelDriver
from app.drivers.mock import MockDriver
from app.drivers.ninja_ble import NinjaBleDriver
from app.modules.power import PowerModule, UnknownPowerGroupError
from app.modules.modes import ModesError, ModesModule
from app.registry import Registry, UnknownDeviceError, UnknownModeError, UnknownPresetError

CONFIG_ROOT = Path(__file__).resolve().parents[2] / "config"


def make_registry(modes=(), devices=(), zones=(), presets=None):
    loaded = {
        "studio": {"id": "s", "label": "s"},
        "devices": list(devices),
        "zones": list(zones),
        "modes": list(modes),
        "presets": dict(presets or {}),
    }
    return Registry.from_loaded(loaded, {})


@pytest.fixture()
def example_registry():
    data = load_all(CONFIG_ROOT)
    return Registry.from_loaded(data["studios"]["example-studio"], data["profiles"])


@pytest.fixture()
def modes(example_registry):
    plugs = {plug: MockDriver(plug) for plug in ("plug-1", "plug-2", "plug-3")}
    power = PowerModule("power", example_registry, plugs)
    lights = {device: MockDriver(device, initial_state={}) for device in ("demo-key", "demo-rgb", "demo-screen")}
    obs_calls = []
    screens_calls = []

    def obs(scene):
        obs_calls.append(scene)
        return DriverResult(ok=True, state={"scene": scene})

    def screens(mapping):
        screens_calls.append(dict(mapping))
        return {screen: DriverResult(ok=True, state={"theme": spec.get("theme")}) for screen, spec in mapping.items()}

    module = ModesModule("modes", example_registry, power=power, lights=lights, obs=obs, screens=screens)
    module.test_obs_calls = obs_calls
    module.test_screens_calls = screens_calls
    return module


@pytest.mark.unit
def test_apply_demo_stream_ready(modes):
    result = modes.apply_mode("demo_stream", sleep=lambda s: None)
    assert result["mode"] == "demo_stream"
    assert result["kind"] == "mode"
    statuses = {name: sub["status"] for name, sub in result["subsystems"].items()}
    assert statuses == {"power": "ready", "lights": "ready", "obs": "ready", "screens": "ready"}
    assert result["ok"] is True
    assert modes.test_obs_calls == ["Demo - Main"]
    assert modes.test_screens_calls == [{"demo-screen": {"theme": "stream_starting"}}]
    assert modes.power.drivers["plug-1"].state["on"] is True
    assert modes.lights["demo-key"].state == {"intensity": 50, "cct": 4600}
    assert modes.lights["demo-rgb"].state == {"intensity": 25, "hue": 220}
    assert modes.log[-1]["id"] == "demo_stream"


@pytest.mark.unit
def test_apply_unwired_subsystems_skipped_and_named(example_registry):
    module = ModesModule("modes", example_registry)
    result = module.apply_mode("demo_stream", sleep=lambda s: None)
    subs = result["subsystems"]
    assert subs["power"]["status"] == "skipped"
    assert "bench-power" in subs["power"]["skipped"][0]["reason"]
    assert subs["lights"]["status"] == "skipped"
    assert "demo-key" in subs["lights"]["skipped"][0]["reason"]
    assert subs["obs"]["status"] == "skipped"
    assert subs["obs"]["skipped"][0]["target"] == "Demo - Main"
    assert subs["screens"]["status"] == "skipped"
    assert subs["screens"]["skipped"][0]["target"] == "demo-screen"
    assert result["ok"] is True


@pytest.mark.unit
def test_apply_unknown_mode_raises(modes):
    with pytest.raises(UnknownModeError, match="nope"):
        modes.apply_mode("nope", sleep=lambda s: None)


@pytest.mark.unit
def test_apply_unknown_device_raises_before_moving(modes):
    modes.registry._modes["bad"] = {
        "id": "bad",
        "label": "Bad",
        "lights": {"ghost-light": {"intensity": 10}},
    }
    with pytest.raises(UnknownDeviceError, match="ghost-light"):
        modes.apply_mode("bad", sleep=lambda s: None)
    assert "on" not in modes.power.drivers["plug-1"].state


@pytest.mark.unit
def test_failing_plug_degrades_but_mode_continues(modes):
    modes.power.drivers["plug-1"] = MockDriver("plug-1", fail_on=("on",))
    result = modes.apply_mode("demo_stream", sleep=lambda s: None)
    power = result["subsystems"]["power"]
    assert power["status"] == "degraded"
    assert any(not item["ok"] for item in power["applied"])
    assert modes.power.drivers["plug-2"].state["on"] is True
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert result["ok"] is False


@pytest.mark.unit
def test_missing_drivers_degraded_and_named(modes):
    del modes.power.drivers["plug-3"]
    del modes.lights["demo-rgb"]
    result = modes.apply_mode("demo_stream", sleep=lambda s: None)
    power = result["subsystems"]["power"]
    assert power["status"] == "degraded"
    assert any("desk-power" in item["reason"] for item in power["skipped"])
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("demo-rgb" in item["reason"] for item in lights["skipped"])
    assert modes.lights["demo-key"].state["intensity"] == 50


@pytest.mark.unit
def test_out_of_range_light_rejected_before_moving(modes):
    modes.registry._modes["bad"] = {
        "id": "bad",
        "label": "Bad",
        "lights": {"demo-key": {"intensity": 150}},
    }
    with pytest.raises(SafetyViolation, match="intensity"):
        modes.apply_mode("bad", sleep=lambda s: None)
    assert modes.lights["demo-key"].state == {}
    assert "on" not in modes.power.drivers["plug-1"].state


@pytest.mark.unit
def test_scene_key_refused(modes):
    modes.registry._modes["bad"] = {
        "id": "bad",
        "label": "Bad",
        "lights": {"demo-key": {"scene": 3}},
    }
    with pytest.raises(SafetyViolation, match="scene"):
        modes.apply_mode("bad", sleep=lambda s: None)


@pytest.mark.unit
def test_capability_mismatch_skips_key(modes):
    modes.registry._modes["mismatch"] = {
        "id": "mismatch",
        "label": "Mismatch",
        "lights": {"demo-key": {"intensity": 40, "hue": 180}},
    }
    result = modes.apply_mode("mismatch", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert lights["skipped"] == [{"target": "demo-key.hue", "reason": "demo-key cannot do hue (rgb unsupported)"}]
    assert modes.lights["demo-key"].state == {"intensity": 40}


@pytest.mark.unit
def test_uncontrollable_device_skipped(modes):
    modes.registry._modes["cam"] = {
        "id": "cam",
        "label": "Cam",
        "lights": {"demo-cam": {"power": "on"}, "demo-key": {"intensity": 10}},
    }
    modes.lights["demo-cam"] = MockDriver("demo-cam")
    result = modes.apply_mode("cam", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("demo-cam" in item["reason"] for item in lights["skipped"])
    assert modes.lights["demo-key"].state == {"intensity": 10}


@pytest.mark.unit
def test_poweroff_policy_skips_protected(modes):
    """Group-off holds manual-only members by name and still moves the rest."""
    modes.registry._modes["off"] = {
        "id": "off",
        "label": "Off",
        "powerOn": ["bench-power"],
        "powerOff": ["desk-power"],
    }
    result = modes.apply_mode("off", sleep=lambda s: None)
    power = result["subsystems"]["power"]
    assert power["status"] == "ready"
    assert result["ok"] is True
    assert power["protected"] == [
        {"device": "demo-screen", "plug": "plug-3", "reason": "manual-only (tick the box to include)"}
    ]
    assert "on" not in modes.power.drivers["plug-3"].state
    assert modes.power.drivers["plug-1"].state["on"] is True
    assert modes.power.drivers["plug-2"].state["on"] is True


@pytest.mark.unit
def test_poweroff_include_manual_cuts(modes):
    """The protected-zone override cuts manual-only members too."""
    modes.registry._modes["off"] = {
        "id": "off",
        "label": "Off",
        "powerOn": ["bench-power"],
        "powerOff": ["desk-power"],
    }
    result = modes.apply_mode("off", sleep=lambda s: None, include_manual=True)
    power = result["subsystems"]["power"]
    assert power["status"] == "ready"
    assert power["protected"] == []
    assert modes.power.drivers["plug-3"].state["on"] is False


@pytest.mark.unit
def test_auto_boot_kicks_job_when_power_ready(modes):
    """Flagged modes boot OBS in the background instead of switching at once."""
    modes.registry._modes["pc"] = {
        "id": "pc",
        "label": "PC",
        "powerOn": ["bench-power"],
        "obsScene": "Main",
        "obsCollection": "ScottyPhoton",
        "autoStartObs": True,
    }
    seen = {}
    modes.obs_boot = lambda scene, collection: seen.update(scene=scene, collection=collection) or ({"id": "job9"}, True)
    result = modes.apply_mode("pc", sleep=lambda s: None)
    obs = result["subsystems"]["obs"]
    assert obs["status"] == "skipped"
    assert obs["boot_job"] == "job9"
    assert "job9" in obs["skipped"][0]["reason"]
    assert seen == {"scene": "Main", "collection": "ScottyPhoton"}
    assert modes.test_obs_calls == []


@pytest.mark.unit
def test_auto_boot_falls_back_without_ready_power(modes):
    """No kick when the plugs never came up; the normal switch runs instead."""
    modes.power = None
    modes.registry._modes["pc"] = {
        "id": "pc",
        "label": "PC",
        "powerOn": ["bench-power"],
        "obsScene": "Main",
        "autoStartObs": True,
    }
    called = []
    modes.obs_boot = lambda scene, collection: called.append((scene, collection)) or ({"id": "x"}, True)
    result = modes.apply_mode("pc", sleep=lambda s: None)
    assert called == []
    assert modes.test_obs_calls == ["Main"]
    assert "boot_job" not in result["subsystems"]["obs"]


@pytest.mark.unit
def test_auto_boot_without_starter_switches_at_once(modes):
    """Unwired starter degrades to the immediate switch (undo path)."""
    modes.registry._modes["pc"] = {
        "id": "pc",
        "label": "PC",
        "powerOn": ["bench-power"],
        "obsScene": "Main",
        "autoStartObs": True,
    }
    assert modes.obs_boot is None
    modes.apply_mode("pc", sleep=lambda s: None)
    assert modes.test_obs_calls == ["Main"]


@pytest.mark.unit
def test_unknown_power_group_raises(modes):
    modes.registry._modes["bad"] = {"id": "bad", "label": "Bad", "powerOn": ["nope-group"]}
    with pytest.raises(UnknownPowerGroupError, match="nope-group"):
        modes.apply_mode("bad", sleep=lambda s: None)


@pytest.mark.unit
def test_gvm_keys_translated_per_key(modes):
    modes.registry._devices["demo-key"]["driver"] = "gvm"
    result = modes.apply_mode("demo_work", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-screen"].state == {"power": "on"}
    modes.registry._modes["g"] = {
        "id": "g",
        "label": "G",
        "lights": {"demo-key": {"intensity": 30, "cct": 5000}},
    }
    modes.apply_mode("g", sleep=lambda s: None)
    assert modes.lights["demo-key"].state == {"brightness": 30, "page": "cct", "cct": 5000}
    calls = [call for call in modes.lights["demo-key"].calls if call[0] == "apply"]
    assert [sorted(call[1]) for call in calls] == [["brightness"], ["page"], ["cct"]]
    modes.registry._devices["demo-rgb"]["driver"] = "gvm"
    modes.registry._modes["h"] = {
        "id": "h",
        "label": "H",
        "lights": {"demo-rgb": {"hue": 220, "saturation": 60}},
    }
    hued = modes.apply_mode("h", sleep=lambda s: None)
    assert hued["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-rgb"].state == {"page": "hsi", "hue": 220, "saturation": 60}


@pytest.mark.unit
def test_unknown_driver_family_degraded(modes):
    modes.registry._devices["demo-screen"]["driver"] = "hyperlight"
    result = modes.apply_mode("demo_work", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("hyperlight" in item["reason"] for item in lights["skipped"])


@pytest.mark.unit
def test_apply_preset_lights_ready(modes):
    result = modes.apply_preset("default", sleep=lambda s: None)
    assert result["kind"] == "preset"
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-key"].state == {"intensity": 50, "cct": 4600}
    assert modes.lights["demo-rgb"].state == {"intensity": 25, "hue": 220, "saturation": 60}
    assert result["subsystems"]["power"]["status"] == "skipped"


@pytest.mark.unit
def test_apply_unknown_preset_raises(modes):
    with pytest.raises(UnknownPresetError, match="nope"):
        modes.apply_preset("nope", sleep=lambda s: None)


@pytest.mark.unit
def test_failing_obs_degraded(modes):
    modes.obs = lambda scene: DriverResult(ok=False, error="obs down")
    result = modes.apply_mode("demo_stream", sleep=lambda s: None)
    obs = result["subsystems"]["obs"]
    assert obs["status"] == "degraded"
    assert obs["applied"][0]["error"] == "obs down"
    assert result["ok"] is False


@pytest.mark.unit
def test_plan_custom_validates_like_modes(modes):
    plan = modes.plan_custom("orch-x", {"lights": {"demo-key": {"intensity": 30}}})
    assert plan["kind"] == "custom"
    assert plan["lights"]["devices"][0]["device"] == "demo-key"
    with pytest.raises(SafetyViolation, match="intensity"):
        modes.plan_custom("orch-x", {"lights": {"demo-key": {"intensity": 999}}}, orch_caps=False)
    with pytest.raises(ModesError, match="object"):
        modes.plan_custom("orch-x", ["not", "a", "dict"])


@pytest.mark.unit
def test_describe_reports_readiness(modes):
    described = modes.describe()
    assert described["default"] == "demo_work"
    assert described["subsystems"]["power"] == "ready"
    assert described["subsystems"]["obs"] == "ready"
    bare = ModesModule("modes", modes.registry)
    assert bare.describe()["subsystems"] == {
        "power": "missing",
        "lights": "missing",
        "obs": "missing",
        "screens": "missing",
    }


class FadeDriver:
    """Fade-capable fake: records apply/fade calls like MockDriver."""

    def __init__(self, driver_id):
        self.driver_id = driver_id
        self.state = {}
        self.calls = []

    def apply(self, command):
        self.calls.append(("apply", dict(command)))
        self.state.update(command)
        return DriverResult(ok=True, state=dict(self.state))

    def fade(self, command, dwell_s):
        self.calls.append(("fade", dict(command), dwell_s))
        self.state.update(command)
        return DriverResult(ok=True, state=dict(self.state))


class InstantDriver:
    """Fade-less fake: apply only, like the GVM driver."""

    def __init__(self, driver_id):
        self.driver_id = driver_id
        self.state = {}
        self.calls = []

    def apply(self, command):
        self.calls.append(("apply", dict(command)))
        self.state.update(command)
        return DriverResult(ok=True, state=dict(self.state))


DMX_PROFILES = {
    "dmx-bicolor": {
        "spec": {"intensityRange": [0, 100], "cctRange": [2500, 8500]},
        "capabilities": {"intensity": True, "cct": True, "rgb": False},
    },
    "dmx-dimmer": {
        "spec": {"intensityRange": [0, 100]},
        "capabilities": {"intensity": True, "cct": False, "rgb": False},
    },
}


def make_dmx_registry():
    devices = [
        {
            "id": "dmx-key",
            "name": "DMX key",
            "type": "light",
            "zone": "bench",
            "profile": "dmx-bicolor",
            "controllable": True,
            "driver": "dmx",
            "driverAddress": {"dmx": {"dimmer": 1, "cct": 2}},
        },
        {
            "id": "dmx-fill",
            "name": "DMX fill",
            "type": "light",
            "zone": "bench",
            "profile": "dmx-dimmer",
            "controllable": True,
            "driver": "dmx",
            "driverAddress": {"dmx": {"dimmer": 20}},
        },
        {
            "id": "dmx-broken",
            "name": "DMX broken",
            "type": "light",
            "zone": "bench",
            "profile": "dmx-dimmer",
            "controllable": True,
            "driver": "dmx",
        },
    ]
    loaded = {
        "studio": {"id": "s", "label": "s"},
        "devices": devices,
        "zones": [{"id": "bench"}],
        "modes": [],
        "presets": {},
    }
    return Registry.from_loaded(loaded, DMX_PROFILES)


@pytest.fixture()
def dmx_modes():
    registry = make_dmx_registry()
    lights = {device: FadeDriver(device) for device in ("dmx-key", "dmx-fill", "dmx-broken")}
    return ModesModule("modes", registry, lights=lights)


@pytest.mark.unit
def test_dmx_keys_translate_and_apply(dmx_modes):
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"dmx-key": {"intensity": 5, "cct": 5600}, "dmx-fill": {"intensity": 3}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert dmx_modes.lights["dmx-key"].state == {"intensity": 5, "cct": 5600}
    assert dmx_modes.lights["dmx-fill"].state == {"intensity": 3}
    calls = [call for call in dmx_modes.lights["dmx-key"].calls if call[0] == "apply"]
    assert [sorted(call[1]) for call in calls] == [["intensity"], ["cct"]]


@pytest.mark.unit
def test_dmx_missing_channel_map_degraded(dmx_modes):
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"dmx-broken": {"intensity": 5}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("dmx-broken" in item["reason"] for item in lights["skipped"])


@pytest.mark.unit
def test_dmx_power_key_skipped_with_hint(dmx_modes):
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"dmx-key": {"power": "off"}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("intensity 0" in item["reason"] for item in lights["skipped"])
    assert dmx_modes.lights["dmx-key"].state == {}


@pytest.mark.unit
def test_intensity_zero_plans_dark_ready(dmx_modes):
    """intensity 0 is a legal look (dark), not a rejection, on every family."""
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"dmx-key": {"intensity": 0}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert dmx_modes.lights["dmx-key"].state == {"intensity": 0}


@pytest.mark.unit
def test_gvm_zero_and_power_off(modes):
    modes.registry._devices["demo-key"]["driver"] = "gvm"
    modes.registry._modes["dark"] = {
        "id": "dark",
        "label": "Dark",
        "lights": {"demo-key": {"intensity": 0}},
    }
    result = modes.apply_mode("dark", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-key"].state == {"brightness": 0}
    modes.registry._modes["off"] = {
        "id": "off",
        "label": "Off",
        "lights": {"demo-key": {"power": "off"}},
    }
    result = modes.apply_mode("off", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-key"].state == {"brightness": 0, "power": "off"}


@pytest.mark.unit
def test_dmx_cct_without_channel_skipped(dmx_modes):
    dmx_modes.registry._devices["dmx-fill"]["profile"] = "dmx-bicolor"
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"dmx-fill": {"intensity": 3, "cct": 5600}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("CCT" in item["reason"] for item in lights["skipped"])
    assert dmx_modes.lights["dmx-fill"].state == {"intensity": 3}


@pytest.mark.unit
def test_mode_fade_calls_driver_fade(dmx_modes):
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "fade_s": 0.5,
        "lights": {"dmx-key": {"intensity": 5, "cct": 5600}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    calls = dmx_modes.lights["dmx-key"].calls
    assert calls == [("fade", {"intensity": 5, "cct": 5600}, 0.5)]


@pytest.mark.unit
def test_per_light_fade_overrides_mode(dmx_modes):
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "fade_s": 0.5,
        "lights": {"dmx-key": {"intensity": 5, "fade_s": 0}, "dmx-fill": {"intensity": 3}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert dmx_modes.lights["dmx-key"].calls == [("apply", {"intensity": 5})]
    assert dmx_modes.lights["dmx-fill"].calls == [("fade", {"intensity": 3}, 0.5)]


@pytest.mark.unit
def test_apply_time_fade_overrides_all(dmx_modes):
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "fade_s": 0.5,
        "lights": {"dmx-key": {"intensity": 5, "fade_s": 0.1}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None, fade_s=1.5)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert dmx_modes.lights["dmx-key"].calls == [("fade", {"intensity": 5}, 1.5)]


@pytest.mark.unit
def test_fade_unsupported_applies_instantly_with_note(dmx_modes):
    dmx_modes.lights["dmx-key"] = InstantDriver("dmx-key")
    dmx_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "fade_s": 0.5,
        "lights": {"dmx-key": {"intensity": 5}},
    }
    result = dmx_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "ready"
    assert dmx_modes.lights["dmx-key"].state == {"intensity": 5}
    assert any("dmx-key" in item["reason"] for item in lights["notes"])


@pytest.mark.unit
def test_bad_fade_rejected_before_moving(dmx_modes):
    dmx_modes.registry._modes["bad"] = {
        "id": "bad",
        "label": "Bad",
        "fade_s": "soon",
        "lights": {"dmx-key": {"intensity": 5}},
    }
    with pytest.raises(ModesError, match="fade_s"):
        dmx_modes.apply_mode("bad", sleep=lambda s: None)
    assert dmx_modes.lights["dmx-key"].state == {}
    assert dmx_modes.lights["dmx-key"].calls == []
    dmx_modes.registry._modes["bad"]["fade_s"] = 0
    dmx_modes.registry._modes["bad"]["lights"] = {"dmx-key": {"intensity": 5, "fade_s": -1}}
    with pytest.raises(ModesError, match="fade_s"):
        dmx_modes.apply_mode("bad", sleep=lambda s: None)
    assert dmx_modes.lights["dmx-key"].calls == []


@pytest.mark.unit
def test_orch_cap_clamps_and_reports(dmx_modes):
    dmx_modes.registry._devices["dmx-key"]["orchCap"] = {"intensity": 20}
    result = dmx_modes.apply_custom(
        "orch-x", {"lights": {"dmx-key": {"intensity": 50, "cct": 5600}}}, sleep=lambda s: None
    )
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "ready"
    assert dmx_modes.lights["dmx-key"].state == {"intensity": 20, "cct": 5600}
    assert lights["capped"] == [{"target": "dmx-key", "key": "intensity", "asked": 50, "capped": 20}]


@pytest.mark.unit
def test_orch_cap_applies_all_families(modes):
    modes.registry._devices["demo-key"]["orchCap"] = {"intensity": 10}
    result = modes.apply_custom("orch-x", {"lights": {"demo-key": {"intensity": 30}}}, sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-key"].state == {"intensity": 10}
    assert result["subsystems"]["lights"]["capped"][0]["capped"] == 10


@pytest.mark.unit
def test_authored_modes_ignore_orch_cap(modes):
    modes.registry._devices["demo-key"]["orchCap"] = {"intensity": 10}
    modes.registry._modes["bright"] = {
        "id": "bright",
        "label": "Bright",
        "lights": {"demo-key": {"intensity": 60}},
    }
    result = modes.apply_mode("bright", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-key"].state == {"intensity": 60}
    assert result["subsystems"]["lights"]["capped"] == []


@pytest.mark.unit
def test_apply_power_delay_staggers_plugs(modes):
    sleeps = []
    result = modes.apply_mode("demo_stream", sleep=sleeps.append, power_delay_s=0.5)
    assert result["subsystems"]["power"]["status"] == "ready"
    assert sleeps == [0.5]
    assert modes.power.drivers["plug-1"].state["on"] is True


@pytest.mark.unit
def test_apply_power_delay_defaults_instant(modes):
    sleeps = []
    result = modes.apply_mode("demo_stream", sleep=sleeps.append)
    assert result["subsystems"]["power"]["status"] == "ready"
    assert sleeps == []


@pytest.mark.unit
def test_bad_power_delay_rejected_before_moving(modes):
    with pytest.raises(ModesError, match="power_delay_s"):
        modes.apply_mode("demo_stream", sleep=lambda s: None, power_delay_s="soon")
    with pytest.raises(ModesError, match="power_delay_s"):
        modes.apply_mode("demo_stream", sleep=lambda s: None, power_delay_s=5.5)
    assert "on" not in modes.power.drivers["plug-1"].state


@pytest.mark.unit
def test_preset_fade_and_dmx(dmx_modes):
    dmx_modes.registry._presets["look"] = {
        "label": "Look",
        "fade_s": 0.5,
        "lights": {"dmx-key": {"intensity": 5}},
    }
    result = dmx_modes.apply_preset("look", sleep=lambda s: None)
    assert result["kind"] == "preset"
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert dmx_modes.lights["dmx-key"].calls == [("fade", {"intensity": 5}, 0.5)]


@pytest.mark.unit
def test_custom_skips_orch_cap_when_asked(modes):
    """Authored shows bypass the orchestrator intensity cap (they are not orchestrator asks)."""
    modes.registry._devices["demo-key"]["orchCap"] = {"intensity": 10}
    result = modes.apply_custom(
        "show-x", {"lights": {"demo-key": {"intensity": 30}}}, sleep=lambda s: None, orch_caps=False
    )
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert modes.lights["demo-key"].state == {"intensity": 30}
    assert result["subsystems"]["lights"]["capped"] == []


@pytest.mark.unit
def test_custom_scene_refused_unless_allowed(modes):
    """Scenes stay refused on the automation path; confirmed shows may pass."""
    with pytest.raises(SafetyViolation, match="scene"):
        modes.apply_custom("orch-x", {"lights": {"demo-key": {"scene": 3}}}, sleep=lambda s: None)
    result = modes.apply_custom(
        "show-x", {"lights": {"demo-key": {"scene": 3}}}, sleep=lambda s: None, allow_scenes=True
    )
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert ("apply", {"scene": 3}) in modes.lights["demo-key"].calls


@pytest.mark.unit
def test_gvm_keys_plan_page_first_scene_last(modes):
    """GVM plans follow the proven bench order, not JSON key order."""
    modes.registry._devices["demo-rgb"]["driver"] = "gvm"
    plan = modes.plan_custom(
        "show-x",
        {"lights": {"demo-rgb": {"hue": 220, "intensity": 100, "page": "hsi",
                                 "saturation": 60, "scene": 3}}},
        allow_scenes=True,
    )
    keys = [key for key, _value in plan["lights"]["devices"][0]["commands"]]
    assert keys == ["page", "brightness", "hue", "saturation", "scene"]


@pytest.mark.unit
def test_gvm_plan_infers_page_for_color_keys(modes):
    """Automation looks announce their page: hue without page still lands on HSI."""
    modes.registry._devices["demo-rgb"]["driver"] = "gvm"
    plan = modes.plan_custom("look", {"lights": {"demo-rgb": {"hue": 220, "saturation": 60}}})
    keys = [key for key, _value in plan["lights"]["devices"][0]["commands"]]
    assert keys == ["page", "hue", "saturation"]
    assert plan["lights"]["devices"][0]["commands"][0] == ("page", "hsi")


@pytest.mark.unit
def test_gvm_plan_leaves_brightness_without_page(modes):
    """Brightness-only looks stay on the panel's current page (no CCT yank)."""
    modes.registry._devices["demo-key"]["driver"] = "gvm"
    plan = modes.plan_custom("look", {"lights": {"demo-key": {"intensity": 5}}})
    keys = [key for key, _value in plan["lights"]["devices"][0]["commands"]]
    assert keys == ["brightness"]


class BatchDriver:
    """Fake batch-capable driver: records apply_many, explodes on apply."""

    def __init__(self, results=None):
        self.batches = []
        self.results = results

    def apply(self, command):
        raise AssertionError("batch driver must not take single applies")

    def apply_many(self, commands):
        self.batches.append(commands)
        if self.results is not None:
            return self.results
        return [DriverResult(ok=True, state=dict(cmd)) for cmd in commands]


@pytest.mark.unit
def test_exec_batches_multi_key_steps(modes):
    modes.lights["demo-key"] = BatchDriver()
    result = modes.apply_custom(
        "show-x", {"lights": {"demo-key": {"intensity": 40, "cct": 5000}}}, sleep=lambda s: None
    )
    applied = result["subsystems"]["lights"]["applied"]
    assert [(item["key"], item["value"]) for item in applied] == [("intensity", 40), ("cct", 5000)]
    assert all(item["ok"] for item in applied)
    assert modes.lights["demo-key"].batches == [[{"intensity": 40}, {"cct": 5000}]]


@pytest.mark.unit
def test_exec_batch_shortfall_fails_missing_keys(modes):
    modes.lights["demo-key"] = BatchDriver(results=[DriverResult(ok=True, state={})])
    result = modes.apply_custom(
        "show-x", {"lights": {"demo-key": {"intensity": 40, "cct": 5000}}}, sleep=lambda s: None
    )
    applied = result["subsystems"]["lights"]["applied"]
    assert [item["ok"] for item in applied] == [True, False]
    assert "too few" in applied[1]["error"]


NINJA_PROFILES = {
    "ninja-bicolor": {
        "spec": {"intensityRange": [0, 100], "cctRange": [2500, 8500]},
        "capabilities": {"intensity": True, "cct": True, "rgb": False, "ble": True},
        "effects": [{"name": "steady", "photoRisk": "none"}, {"name": "TV", "photoRisk": "intense"}],
    },
    "ninja-fixed": {
        "spec": {"intensityRange": [0, 100], "fixedTemp": True, "colorTempK": 5600},
        "capabilities": {"intensity": True, "cct": False, "rgb": False, "ble": True},
    },
}


def make_ninja_registry():
    devices = [
        {
            "id": "ninja-key",
            "name": "Ninja key",
            "type": "light",
            "zone": "bench",
            "profile": "ninja-bicolor",
            "controllable": True,
            "driver": "ninja",
            "driverAddress": {"channel": 3, "group": "A"},
            "orchCap": {"intensity": 10},
        },
        {
            "id": "ninja-fixed",
            "name": "Ninja fixed",
            "type": "light",
            "zone": "bench",
            "profile": "ninja-fixed",
            "controllable": True,
            "driver": "ninja",
            "driverAddress": {"channel": 3, "group": "B"},
        },
        {
            "id": "ninja-broken",
            "name": "Ninja broken",
            "type": "light",
            "zone": "bench",
            "profile": "ninja-fixed",
            "controllable": True,
            "driver": "ninja",
        },
    ]
    loaded = {
        "studio": {"id": "s", "label": "s"},
        "devices": devices,
        "zones": [{"id": "bench"}],
        "modes": [],
        "presets": {},
    }
    return Registry.from_loaded(loaded, NINJA_PROFILES)


@pytest.fixture()
def ninja_modes():
    registry = make_ninja_registry()
    lights = {
        "ninja-key": NinjaBleDriver("ninja-key", 3, "A", backend="mock"),
        "ninja-fixed": NinjaBleDriver("ninja-fixed", 3, "B", backend="mock"),
        "ninja-broken": NinjaBleDriver("ninja-broken", 3, "C", backend="mock"),
    }
    return ModesModule("modes", registry, lights=lights)


@pytest.mark.unit
def test_ninja_keys_merge_into_one_broadcast(ninja_modes):
    ninja_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"ninja-key": {"intensity": 5, "cct": 5600}},
    }
    result = ninja_modes.apply_mode("look", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    driver = ninja_modes.lights["ninja-key"]
    assert driver.look["brightness"] == 5
    assert driver.look["cct"] == 5600
    published = driver.advertiser.published
    assert len(published) == 2  # one look, two repeat sends
    frame = bytes.fromhex(published[0]["payload"])
    assert frame[7] == 0x19 and frame[9] == 56
    assert frame[10] == frame[21] == 5


@pytest.mark.unit
def test_ninja_power_off_and_zero_dark(ninja_modes):
    ninja_modes.registry._modes["off"] = {
        "id": "off",
        "label": "Off",
        "lights": {"ninja-key": {"power": "off"}},
    }
    result = ninja_modes.apply_mode("off", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert ninja_modes.lights["ninja-key"].look["brightness"] == 0
    ninja_modes.registry._modes["dark"] = {
        "id": "dark",
        "label": "Dark",
        "lights": {"ninja-key": {"intensity": 0}},
    }
    result = ninja_modes.apply_mode("dark", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"


@pytest.mark.unit
def test_ninja_fixed_temp_cct_skipped(ninja_modes):
    ninja_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"ninja-fixed": {"intensity": 4, "cct": 5600}},
    }
    result = ninja_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("cct" in item["reason"] for item in lights["skipped"])
    assert ninja_modes.lights["ninja-fixed"].look["brightness"] == 4


@pytest.mark.unit
def test_ninja_bad_address_map_degraded(ninja_modes):
    ninja_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"ninja-broken": {"intensity": 5}},
    }
    result = ninja_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("bad Ninja address map" in item["reason"] for item in lights["skipped"])
    assert ninja_modes.lights["ninja-broken"].advertiser.published == []


@pytest.mark.unit
def test_ninja_unsupported_key_skipped(ninja_modes):
    ninja_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"ninja-key": {"intensity": 5, "gm": 3}},
    }
    result = ninja_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "degraded"
    assert any("does not support gm" in item["reason"] for item in lights["skipped"])
    assert ninja_modes.lights["ninja-key"].look["brightness"] == 5


@pytest.mark.unit
def test_ninja_ai_cap_clamps_and_reports(ninja_modes):
    result = ninja_modes.apply_custom(
        "ai-x", {"lights": {"ninja-key": {"intensity": 50}}}, sleep=lambda s: None
    )
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "ready"
    assert ninja_modes.lights["ninja-key"].look["brightness"] == 10
    assert lights["capped"] == [{"target": "ninja-key", "key": "intensity", "asked": 50, "capped": 10}]


@pytest.mark.unit
def test_ninja_fade_applies_instantly_with_note(ninja_modes):
    ninja_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "fade_s": 0.5,
        "lights": {"ninja-key": {"intensity": 5}},
    }
    result = ninja_modes.apply_mode("look", sleep=lambda s: None)
    lights = result["subsystems"]["lights"]
    assert lights["status"] == "ready"
    assert ninja_modes.lights["ninja-key"].look["brightness"] == 5
    assert any("ninja-key" in item["reason"] for item in lights["notes"])


@pytest.mark.unit
def test_ninja_scene_plans_for_confirmed_shows(ninja_modes):
    plan = ninja_modes.plan_custom(
        "show-x",
        {"lights": {"ninja-key": {"scene": 3, "intensity": 5}}},
        allow_scenes=True,
    )
    assert plan["lights"]["devices"][0]["commands"] == [("brightness", 5), ("scene", 3)]


IR_PROFILES = {
    "strip": {
        "spec": {},
        "capabilities": {"ir": True, "intensity": True, "rgb": True},
    },
}


class FakeIrUsb:
    """Recording stand-in for the IR serial transport (emits nothing)."""

    def __init__(self):
        self.sent = []

    def apply(self, command):
        self.sent.append(list(command["send"]))
        return DriverResult(ok=True, state={"sent": command["send"]})


def make_ir_registry():
    loaded = {
        "studio": {"id": "s", "label": "s"},
        "devices": [
            {
                "id": "strip",
                "name": "Strip",
                "type": "lightstrip",
                "zone": "bench",
                "profile": "strip",
                "controllable": True,
                "driver": "ir",
            }
        ],
        "zones": [{"id": "bench"}],
        "modes": [],
        "presets": {},
    }
    return Registry.from_loaded(loaded, IR_PROFILES)


@pytest.fixture()
def ir_modes(tmp_path):
    import json as json_module

    store = tmp_path / "strip.json"
    store.write_text(
        json_module.dumps(
            {
                "on": {"code": [0, 239, 3]},
                "off": {"code": [0, 239, 2]},
                "red": {"code": [0, 239, 4]},
                "azure": {"code": [0, 239, 17]},
            }
        ),
        encoding="utf-8",
    )
    usb = FakeIrUsb()
    lights = {"strip": IrLabelDriver("strip", store, usb=usb, settle_s=0)}
    module = ModesModule("modes", make_ir_registry(), lights=lights)
    module.test_usb = usb
    return module


@pytest.mark.unit
def test_ir_power_and_intensity_flip_labels(ir_modes):
    ir_modes.registry._modes["off"] = {
        "id": "off",
        "label": "Off",
        "lights": {"strip": {"power": "off"}},
    }
    result = ir_modes.apply_mode("off", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    ir_modes.registry._modes["on"] = {
        "id": "on",
        "label": "On",
        "lights": {"strip": {"intensity": 50}},
    }
    result = ir_modes.apply_mode("on", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    ir_modes.registry._modes["dark"] = {
        "id": "dark",
        "label": "Dark",
        "lights": {"strip": {"intensity": 0}},
    }
    result = ir_modes.apply_mode("dark", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert ir_modes.test_usb.sent == [[0, 239, 2], [0, 239, 3], [0, 239, 2]]


@pytest.mark.unit
def test_ir_color_and_hue_send_buttons(ir_modes):
    ir_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"strip": {"color": "azure"}},
    }
    result = ir_modes.apply_mode("look", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    ir_modes.registry._modes["warm"] = {
        "id": "warm",
        "label": "Warm",
        "lights": {"strip": {"hue": 0}},
    }
    result = ir_modes.apply_mode("warm", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert ir_modes.test_usb.sent == [[0, 239, 17], [0, 239, 4]]


@pytest.mark.unit
def test_ir_hue_sat_maps_nearest_measured(ir_modes):
    ir_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"strip": {"hue": 210, "saturation": 100}},
    }
    result = ir_modes.apply_mode("look", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"
    assert ir_modes.test_usb.sent == [[0, 239, 17]]  # azure reads nearest 210 blue


@pytest.mark.unit
def test_ir_unknown_and_unsupported_skipped(ir_modes):
    ir_modes.registry._modes["look"] = {
        "id": "look",
        "label": "Look",
        "lights": {"strip": {"saturation": 50}},
    }
    result = ir_modes.apply_mode("look", sleep=lambda s: None)
    assert any("needs hue" in item["reason"] for item in result["subsystems"]["lights"]["skipped"])
    ir_modes.registry._modes["look"]["lights"] = {"strip": {"color": "puce"}}
    result = ir_modes.apply_mode("look", sleep=lambda s: None)
    assert any("unknown strip color" in item["reason"] for item in result["subsystems"]["lights"]["skipped"])
    ir_modes.registry._modes["look"]["lights"] = {"strip": {"cct": 5000}}
    result = ir_modes.apply_mode("look", sleep=lambda s: None)
    assert any("does not support cct" in item["reason"] for item in result["subsystems"]["lights"]["skipped"])
    assert ir_modes.test_usb.sent == []


@pytest.mark.unit
def test_ir_bad_values_rejected_before_moving(ir_modes):
    ir_modes.registry._modes["bad"] = {
        "id": "bad",
        "label": "Bad",
        "lights": {"strip": {"power": "dim"}},
    }
    with pytest.raises(ModesError, match="power"):
        ir_modes.apply_mode("bad", sleep=lambda s: None)
    ir_modes.registry._modes["bad"]["lights"] = {"strip": {"hue": "warm"}}
    with pytest.raises(ModesError, match="hue"):
        ir_modes.apply_mode("bad", sleep=lambda s: None)
    ir_modes.registry._modes["bad"]["lights"] = {"strip": {"hue": 200, "saturation": 150}}
    with pytest.raises(ModesError, match="saturation"):
        ir_modes.apply_mode("bad", sleep=lambda s: None)
    assert ir_modes.test_usb.sent == []


@pytest.mark.unit
def test_scene_values_validated_when_allowed(modes):
    """Allowed scenes still face value checks: GVM ints 1-18 (+candle), Ninja 0-15|name."""
    modes.registry._devices["demo-rgb"]["driver"] = "gvm"
    with pytest.raises(ModesError, match="scene"):
        modes.plan_custom("x", {"lights": {"demo-rgb": {"scene": 99}}}, allow_scenes=True)
    with pytest.raises(ModesError, match="scene"):
        modes.plan_custom("x", {"lights": {"demo-rgb": {"scene": "strobe"}}}, allow_scenes=True)
    plan = modes.plan_custom("x", {"lights": {"demo-rgb": {"scene": "candle"}}}, allow_scenes=True)
    assert ("scene", 3) in plan["lights"]["devices"][0]["commands"]
    modes.registry._devices["ninja-x"] = {
        "id": "ninja-x",
        "name": "Ninja X",
        "type": "light",
        "zone": "bench",
        "profile": "viltrox-ninja-10",
        "controllable": True,
        "driver": "ninja",
        "driverAddress": {"channel": 3, "group": "A"},
    }
    with pytest.raises(ModesError, match="scene"):
        modes.plan_custom("x", {"lights": {"ninja-x": {"scene": "bogus"}}}, allow_scenes=True)
    with pytest.raises(ModesError, match="scene"):
        modes.plan_custom("x", {"lights": {"ninja-x": {"scene": 42}}}, allow_scenes=True)
    named = modes.plan_custom("x", {"lights": {"ninja-x": {"scene": "candlelight"}}}, allow_scenes=True)
    assert named["lights"]["skipped"] or named["lights"]["devices"]


@pytest.mark.unit
def test_scene_values_coerce_model_strings(modes):
    """LLMs emit scenes as strings: numbers, 'scene N', and names all normalize."""
    modes.registry._devices["demo-rgb"]["driver"] = "gvm"
    plan = modes.plan_custom("x", {"lights": {"demo-rgb": {"scene": "1"}}}, allow_scenes=True)
    assert ("scene", 1) in plan["lights"]["devices"][0]["commands"]
    plan = modes.plan_custom("x", {"lights": {"demo-rgb": {"scene": "scene 3"}}}, allow_scenes=True)
    assert ("scene", 3) in plan["lights"]["devices"][0]["commands"]
    plan = modes.plan_custom("x", {"lights": {"demo-rgb": {"scene": 3.0}}}, allow_scenes=True)
    assert ("scene", 3) in plan["lights"]["devices"][0]["commands"]
    modes.registry._devices["ninja-x"] = {
        "id": "ninja-x",
        "name": "Ninja X",
        "type": "light",
        "zone": "bench",
        "profile": "viltrox-ninja-10",
        "controllable": True,
        "driver": "ninja",
        "driverAddress": {"channel": 3, "group": "A"},
    }
    named = modes.plan_custom("x", {"lights": {"ninja-x": {"scene": "6"}}}, allow_scenes=True)
    assert any(item["target"] == "ninja-x" for item in named["lights"]["skipped"])


@pytest.mark.unit
def test_preset_with_scenes_saves_shape_and_applies(modes):
    """Scene presets are explicit-click artifacts: save gate and apply both allow them."""
    from app.modules.modes import lights_have_scenes

    assert lights_have_scenes({"demo-key": {"scene": 3}}) is True
    assert lights_have_scenes({"demo-key": {"intensity": 10}}) is False
    modes.registry._presets["candle-preset"] = {
        "id": "candle-preset",
        "label": "Candle",
        "lights": {"demo-key": {"scene": 3}},
        "screen": {},
    }
    result = modes.apply_preset("candle-preset", sleep=lambda s: None)
    assert result["subsystems"]["lights"]["status"] == "ready"


@pytest.mark.unit
def test_ninja_steady_look_exits_scene(ninja_modes):
    """Automation looks are complete states: a steady look clears any scene."""
    plan = ninja_modes.plan_custom("x", {"lights": {"ninja-key": {"intensity": 5}}})
    assert ("scene", None) in plan["lights"]["devices"][0]["commands"]
    scene_plan = ninja_modes.plan_custom(
        "y", {"lights": {"ninja-key": {"scene": 9}}}, allow_scenes=True
    )
    assert ("scene", None) not in scene_plan["lights"]["devices"][0]["commands"]


@pytest.mark.unit
def test_dual_transport_routes_scenes(ninja_modes):
    """A dual fixture takes scenes on BLE and honestly skips them on DMX."""
    device = ninja_modes.registry._devices["ninja-key"]
    device["driver"] = "dmx"
    device["driverAddress"] = {"channel": 3, "group": "A", "dmx": {"dimmer": 1, "cct": 2}}
    device["transport"] = "ble"
    ble = ninja_modes.plan_custom(
        "x", {"lights": {"ninja-key": {"scene": "candlelight"}}}, allow_scenes=True
    )
    assert ("scene", "candlelight") in ble["lights"]["devices"][0]["commands"]
    device["transport"] = "dmx"
    dmx = ninja_modes.plan_custom(
        "y", {"lights": {"ninja-key": {"scene": "candlelight"}}}, allow_scenes=True
    )
    assert any("does not support scene" in item["reason"] for item in dmx["lights"]["skipped"])


@pytest.mark.unit
def test_ninja_without_fx_skips_scene(ninja_modes):
    """A scene select for a model without FX effects skips honestly (no strobe)."""
    plan = ninja_modes.plan_custom(
        "x", {"lights": {"ninja-fixed": {"scene": 9}}}, allow_scenes=True
    )
    assert any("does not play scenes" in item["reason"] for item in plan["lights"]["skipped"])

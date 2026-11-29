# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static regression tests for the dashboard page structure (no JS harness)."""

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


@pytest.mark.unit
def test_dashboard_structure():
    """Dashboard: studio picker, modality runs, AI prompt, zone/power/OBS controls."""
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    for marker in (
        'id="studio"',
        'id="orch-prompt"',
        'id="orch-provider"',
        "orchDirect(",
        "orchSave(",
        "orchRestore(",
        'id="orch-preset-name"',
        'id="orch-restore"',
        'data-panel="modalities"',
        'id="modality-pick"',
        'id="modality-out"',
        "loadModalities(",
        "modalityStart(",
        "modalityRun(",
        "modalityStop(",
        "modalityPoll(",
        ">Start</button>",
        "/presets/",
        "/modalities/",
        "/orchestrator/direct",
        "/orchestrator/save-preset",
    ):
        assert marker in html
    for gone in (
        'data-panel="modes"',
        'data-panel="presentations"',
        "applyMode(",
        "applyPreset(",
        "showRun(",
        "loadShows(",
        "/modes/",
        "/shows/",
    ):
        assert gone not in html
    for marker in (
        'id="actions"',
        'id="undo-btn"',
        'id="orch-scope"',
        'id="orch-scope-zones"',
        'id="orch-scope-lights"',
        "loadScope(",
        "scopeRefresh(",
        "scope_mode",
        'id="zones"',
        'id="power"',
        'id="all-off"',
        'id="all-off-manual"',
        "loadZones(",
        "zonePower(",
        "zoneObsAuto(",
        "Start OBS automatically after boot?",
        "powerAllOff(",
        "/zones/",
        "/power/all-off",
        'id="orch-mic"',
        "orchMic(",
        "SpeechRecognition",
        'id="status"',
        'id="obs"',
        'id="obs-confirm"',
        'id="obs-collection"',
        "loadStatus(",
        ">Refresh</button>",
        "zone-pwr",
        'x.id === "workstation-computer"',
        "obsSwitch(",
        "obsStream(",
        "obsCollection(",
        "obsScreenshot(",
        "obsShotMode(",
        'id="obs-shot-btn"',
        'id="obs-shot-preview"',
        'id="obs-shot"',
        ">Save screenshot to OBS folder</button>",
        "preview: true",
        "/obs/status",
        "/obs/switch",
        "/obs/stream",
        "/obs/collection",
        "/obs/screenshot",
        'data-panel="pcobs"',
        'id="pcobs-collection"',
        'id="pcobs-scene"',
        'id="pcobs-status"',
        'id="pcobs-out"',
        "pcobsStart(",
        "pcobsStop(",
        "pcobsStatus(",
        "/obs/boot",
        "loadActions(",
        "undoLast(",
        "(non-JSON reply",
        "/actions",
        "/actions/undo",
        'id="snap-id"',
        "snapHardware(",
        "/presets/from-hardware",
        'id="hub-confirm"',
        'id="hub-out"',
        "hubRestart(",
        "/api/hub/restart",
    ):
        assert marker in html


@pytest.mark.unit
def test_orch_mic_block_static():
    """Mic block: tall prompt box, auto-direct, guidance, friendly errors.

    File read, not HTTP: must stay green without a socket bind.
    """
    from pathlib import Path as PathLib

    html = (PathLib(__file__).resolve().parents[2] / "backend" / "app" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    for marker in (
        '<textarea id="orch-prompt" rows="6"',
        'id="orch-mic-auto"',
        'id="orch-mic-hint"',
        'id="orch-mic-stop"',
        "orchMicError(",
        "orchMicStop(",
        "ORCH_REC",
        ".abort()",
        "isBrave()",
        "auto-direct on hear",
        "chrome://settings/content/microphone",
    ):
        assert marker in html


@pytest.mark.unit
def test_dashboard_session_recording_static():
    """Dashboard records what its orchestrators send under Control's key scheme.

    Zone/all-off plug switches and orchestrator-directed looks land in the
    same tab session Control and Bench seed from. File read, not HTTP: must
    stay green without a socket bind.
    """
    from pathlib import Path as PathLib

    html = (PathLib(__file__).resolve().parents[2] / "backend" / "app" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    for marker in (
        "sessionStorage",
        "twoc.control.",
        "sessWrite(",
        "recordPlugSwitches(",
        "recordOrchDirectives(",
    ):
        assert marker in html

    def _slice(start, end):
        return html[html.index(start) : html.index(end, html.index(start))]

    assert "recordPlugSwitches(" in _slice("async function zonePower(", "async function zoneObsAuto(")
    assert "recordPlugSwitches(" in _slice("async function powerAllOff(", "let ORCH_CANDIDATE")
    assert "recordOrchDirectives(" in _slice("async function orchDirect(", "async function orchSave(")


@pytest.mark.unit
def test_orchestrator_layout_static():
    """Orchestrator card: separated sections, scoped restore, auto-direct, presets.

    File read, not HTTP: must stay green without a socket bind.
    """
    from pathlib import Path as PathLib

    html = (PathLib(__file__).resolve().parents[2] / "backend" / "app" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    for marker in (
        'class="orch-sec"',
        'affect <select id="orch-targets"',
        '<input type="checkbox" id="orch-mic-auto" checked>',
        "orchDirect(said)",
        "{request: prompt",
        "value === prompt",
        "{request: prompt, error",
        'id="orch-preset-name"',
        'id="orch-preset-list"',
        "<datalist",
        "presetSlug(",
        "ORCH_PRESETS",
        'data-panel="presets"',
        'id="preset-pick"',
        'id="preset-out"',
        "presetApply(",
        "presetRefresh(",
        'id="orch-allow-scenes"',
        'id="orch-full-power"',
        'id="orch-allow-audio"',
        "allow_scenes",
        "ignore_caps",
        "allow_audio",
    ):
        assert marker in html
    assert "orch-preset-id" not in html
    assert html.count('class="orch-sec"') >= 4
    # Restore sits below the scope selectors and describes its scoped behavior.
    assert html.index('id="orch-scope-lights"') < html.index('id="orch-restore"')
    assert "Restore defaults for selection" in html
    # The presets panel applies through the general preset endpoint.
    assert '/presets/" + id + "/apply' in html


@pytest.mark.unit
def test_hub_css_served_and_linked():
    """Shared stylesheet serves as CSS and every human page links it."""
    css = client.get("/hub.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert ".topbar" in css.text
    for path in ("/", "/bench", "/control", "/equipment"):
        page = client.get(path)
        assert page.status_code == 200
        assert 'href="/hub.css"' in page.text


@pytest.mark.unit
def test_colorpad_js_served_and_linked():
    """Shared color-pad component serves as JS and both HSI pages link it."""
    js = client.get("/colorpad.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert "ColorPad" in js.text
    assert "hsvToRgb" in js.text
    for path in ("/control", "/bench"):
        page = client.get(path)
        assert page.status_code == 200
        assert 'src="/colorpad.js"' in page.text


@pytest.mark.unit
def test_equipment_structure():
    """Equipment page: studio/device pickers, facts, key/value editor, save."""
    response = client.get("/equipment")
    assert response.status_code == 200
    html = response.text
    for marker in (
        'id="eq-studio"',
        'id="eq-device"',
        'id="eq-facts"',
        'id="eq-rows"',
        'id="eq-out"',
        "eqAdd(",
        "eqSave(",
        "loadDevices(",
        "/devices/",
        "/details",
        'id="zn-zone"',
        'id="zn-members"',
        'id="zn-device"',
        'id="zn-target"',
        'id="zn-out"',
        "znLoad(",
        "znMove(",
        "/zones",
        "/zone",
    ):
        assert marker in html

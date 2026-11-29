# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bench + studio endpoints for OBS. Passwords pass through, never stored."""

import threading
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core.logging import get_logger
from ..core.safety import SafetyViolation
from ..drivers.obs_ws import DEFAULT_PORT, ObsWsDriver
from ..modules.obsshow import ObsModuleError, ObsShowModule
from ..modules.pcboot import RUNNING, new_job, run_boot
from ..registry import UnknownModeError

log = get_logger("api")
router = APIRouter()


class ObsBody(BaseModel):
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    password: str | None = None


class SwitchBody(ObsBody):
    scene: str


class StreamBody(ObsBody):
    action: str
    confirmed: bool = False


class ScreenshotBody(ObsBody):
    source: str
    image_path: str | None = None
    preview: bool = False
    image_format: str = "png"
    image_width: int | None = None
    image_height: int | None = None
    image_quality: int | None = None


def _screenshot_filename(image_format):
    """Fresh timestamped name (OBS overwrites repeats, so collisions stay harmless)."""
    ext = {"jpeg": "jpg"}.get((image_format or "png").lower(), (image_format or "png").lower())
    return f"screenshot-{datetime.now().strftime('%Y%m%d-%H%M%S')}.{ext}"


def _screenshot_path(module, image_path, image_format):
    """Explicit path wins; otherwise OBS's own folder + a timestamped name.

    Returns (path, error): error names an OBS-side failure (no record
    directory reported) without raising, mirroring the scenes fallback.
    """
    override = (image_path or "").strip() or None
    if override is not None:
        return override, None
    record = module.record_directory()
    if not record.ok:
        return None, record.error or "OBS reported no record directory"
    folder = ((record.state or {}).get("recordDirectory") or "").strip()
    if not folder:
        return None, "OBS reported no record directory"
    return folder.rstrip("/\\") + "/" + _screenshot_filename(image_format), None


def _module(body):
    return ObsShowModule("obs", {"ws": ObsWsDriver("obs-bench", body.host, body.port, body.password)})


@router.post("/api/testbench/obs/state")
def obs_state(body: ObsBody):
    """Connection state. Explicit human trial (Bench)."""
    log.debug("obs state")
    module = None
    try:
        module = _module(body)
        result = module.state_info()
    finally:
        if module is not None:
            module.close()
    return {"ok": result.ok, "state": result.state, "error": result.error}


@router.post("/api/testbench/obs/scenes")
def obs_scenes(body: ObsBody):
    """List scenes plus the current program scene."""
    module = None
    try:
        module = _module(body)
        result = module.list_scenes()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if module is not None:
            module.close()
    return {"ok": result.ok, "state": result.state, "error": result.error}


@router.post("/api/testbench/obs/switch")
def obs_switch(body: SwitchBody):
    """Cut the program feed to a named scene."""
    module = None
    try:
        module = _module(body)
        result = module.switch_scene(body.scene)
    except ObsModuleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if module is not None:
            module.close()
    return {"ok": result.ok, "state": result.state, "error": result.error}


@router.post("/api/testbench/obs/screenshot")
def obs_screenshot(body: ScreenshotBody):
    """Screenshot a source (scene names work): preview pulls the image back,
    otherwise OBS saves to image_path (or its own folder by default)."""
    module = None
    try:
        module = _module(body)
        if body.preview:
            result = module.screenshot_data_source(
                body.source, body.image_format, body.image_width, body.image_height, body.image_quality
            )
            return {"ok": result.ok, "path": None, "state": result.state, "error": result.error}
        path, path_error = _screenshot_path(module, body.image_path, body.image_format)
        if path is None:
            return {"ok": False, "path": None, "state": {}, "error": path_error}
        result = module.screenshot_source(
            body.source, body.image_format, path,
            body.image_width, body.image_height, body.image_quality,
        )
        return {"ok": result.ok, "path": path, "state": result.state, "error": result.error}
    except ObsModuleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if module is not None:
            module.close()


@router.post("/api/testbench/obs/stream")
def obs_stream(body: StreamBody):
    """Start/stop streaming. Refuses without explicit confirmation."""
    module = None
    try:
        module = _module(body)
        result = module.set_streaming(body.action, body.confirmed)
    except (ObsModuleError, SafetyViolation) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if module is not None:
            module.close()
    return {"ok": result.ok, "state": result.state, "error": result.error}


class StudioSwitchBody(BaseModel):
    scene: str


class StudioStreamBody(BaseModel):
    action: str
    confirmed: bool = False


class StudioCollectionBody(BaseModel):
    collection: str


class StudioScreenshotBody(BaseModel):
    source: str | None = None
    image_path: str | None = None
    preview: bool = False
    image_format: str = "png"
    image_width: int | None = None
    image_height: int | None = None
    image_quality: int | None = None


def _registry_or_404(request, studio_id):
    try:
        return request.app.state.registries[studio_id]
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown studio: {studio_id}") from exc


def _studio_obs(request, studio_id):
    """Studio OBS module + safe scene, or None when unconfigured.

    Resolves the studio's selected target from hub-local
    studios.local/obs.json (same store the modes applier uses). The safe
    scene is the studio's break-mode scene when it names one; without it
    a failed switch just fails. Raises ObsCryptoError when the stored
    password is undecryptable (callers report it, never swallow it).
    """
    from ..obs_store import ObsCryptoError, ObsStoreError, resolve_studio

    registry = request.app.state.registries.get(studio_id)
    if registry is None:
        return None
    try:
        creds = resolve_studio(request.app.state.config_root, studio_id)
    except ObsCryptoError:
        raise
    except ObsStoreError:
        return None
    if creds is None:
        return None
    try:
        brb = registry.get_mode("brb")
    except UnknownModeError:
        brb = None
    safe = brb.get("obsScene") if isinstance(brb, dict) else None
    driver = ObsWsDriver("obs-studio", creds["host"], creds["port"], creds["password"])
    return ObsShowModule("obs", {"ws": driver}), safe


@router.get("/api/studios/{studio_id}/obs/status")
def obs_studio_status(studio_id: str, request: Request):
    """Studio OBS at a glance: configured, connected, current scene, streaming."""
    from ..obs_store import ObsCryptoError

    _registry_or_404(request, studio_id)
    try:
        found = _studio_obs(request, studio_id)
    except ObsCryptoError as exc:
        return {
            "configured": True,
            "connected": False,
            "current": None,
            "streaming": None,
            "scenes": [],
            "collection": None,
            "collections": [],
            "error": str(exc),
        }
    if found is None:
        return {
            "configured": False,
            "connected": False,
            "current": None,
            "streaming": None,
            "scenes": [],
            "collection": None,
            "collections": [],
        }
    module, _safe = found
    try:
        scenes = module.list_scenes()
        # One probe when OBS is down (each refused probe burns ~10s on a
        # filtered port); the follow-ups only run when the socket answers.
        stream = module.stream_status() if scenes.ok else None
        collections = module.list_collections() if scenes.ok else None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        module.close()
    names = []
    current = None
    if scenes.ok:
        for entry in (scenes.state or {}).get("scenes") or []:
            if isinstance(entry, dict) and entry.get("sceneName"):
                names.append(entry["sceneName"])
        current = (scenes.state or {}).get("currentProgramSceneName")
    streaming = (stream.state or {}).get("outputActive") if stream is not None and stream.ok else None
    coll_names = []
    coll_current = None
    if collections is not None and collections.ok:
        coll_names = list((collections.state or {}).get("sceneCollections") or [])
        coll_current = (collections.state or {}).get("currentSceneCollectionName")
    return {
        "configured": True,
        "connected": bool(scenes.ok and stream is not None and stream.ok),
        "current": current,
        "streaming": streaming,
        "scenes": names,
        "collection": coll_current,
        "collections": coll_names,
    }


def _studio_obs_or_422(request, studio_id):
    """_studio_obs with honest errors: 422 unconfigured, 502 undecryptable."""
    from ..obs_store import ObsCryptoError

    try:
        found = _studio_obs(request, studio_id)
    except ObsCryptoError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if found is None:
        raise HTTPException(
            status_code=422,
            detail=f"obs not configured for studio {studio_id} (studios.local/obs.json)",
        )
    return found


@router.post("/api/studios/{studio_id}/obs/switch")
def obs_studio_switch(studio_id: str, body: StudioSwitchBody, request: Request):
    """Cut the studio program feed to a scene (safe-scene fallback armed)."""
    _registry_or_404(request, studio_id)
    module, safe = _studio_obs_or_422(request, studio_id)
    try:
        result = module.switch_scene(body.scene, safe)
    except ObsModuleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        module.close()
    return {"ok": result.ok, "state": result.state, "error": result.error}


@router.post("/api/studios/{studio_id}/obs/collection")
def obs_studio_collection(studio_id: str, body: StudioCollectionBody, request: Request):
    """Switch the studio to a named scene collection."""
    _registry_or_404(request, studio_id)
    module, _safe = _studio_obs_or_422(request, studio_id)
    try:
        result = module.set_collection(body.collection)
    except ObsModuleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        module.close()
    return {"ok": result.ok, "state": result.state, "error": result.error}


@router.post("/api/studios/{studio_id}/obs/screenshot")
def obs_studio_screenshot(studio_id: str, body: StudioScreenshotBody, request: Request):
    """Screenshot the program scene (or a named source).

    Blank source resolves the current program scene first. Preview pulls
    the image bytes back; otherwise OBS saves to image_path, or to its own
    folder with a timestamped name when image_path is blank. The reply
    names the saved path so the file is findable.
    """
    _registry_or_404(request, studio_id)
    module, _safe = _studio_obs_or_422(request, studio_id)
    try:
        target = (body.source or "").strip() or None
        if target is None:
            scenes = module.list_scenes()
            if not scenes.ok:
                return {"ok": False, "source": None, "path": None, "state": {}, "error": scenes.error}
            target = (scenes.state or {}).get("currentProgramSceneName")
            if not target:
                return {"ok": False, "source": None, "path": None, "state": {},
                        "error": "no program scene found"}
        if body.preview:
            result = module.screenshot_data_source(
                target, body.image_format, body.image_width, body.image_height, body.image_quality
            )
            return {"ok": result.ok, "source": target, "path": None,
                    "state": result.state, "error": result.error}
        path, path_error = _screenshot_path(module, body.image_path, body.image_format)
        if path is None:
            return {"ok": False, "source": target, "path": None, "state": {}, "error": path_error}
        result = module.screenshot_source(
            target, body.image_format, path,
            body.image_width, body.image_height, body.image_quality,
        )
    except ObsModuleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        module.close()
    return {"ok": result.ok, "source": target, "path": path, "state": result.state, "error": result.error}


@router.post("/api/studios/{studio_id}/obs/stream")
def obs_studio_stream(studio_id: str, body: StudioStreamBody, request: Request):
    """Start/stop the studio stream. Refuses without explicit confirmation."""
    _registry_or_404(request, studio_id)
    module, _safe = _studio_obs_or_422(request, studio_id)
    try:
        result = module.set_streaming(body.action, body.confirmed)
    except (ObsModuleError, SafetyViolation) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        module.close()
    return {"ok": result.ok, "state": result.state, "error": result.error}


# Boot targets: which seat's listener should answer the launch tone.
# The ping phase is shared (any seat's ack proves the wire is live);
# the addressed launch tone fires exactly one seat's allow-list.
OBS_TARGETS = {"workstation": "obs", "testbench": "obs_bench"}


class BootBody(BaseModel):
    scene: str | None = None
    collection: str | None = None
    target: str = "workstation"


class _BootLink:
    """In-process link transport for the boot job (no self-HTTP)."""

    def __init__(self, config_root):
        self.config_root = config_root

    def send_wait(self, command, wait_s):
        from ..drivers.link_audio import LinkError, listen_until, send_tones
        from ..linkproto import frame_for
        from .link import EXPECTED_ACKS, _link_config

        cfg = _link_config(self.config_root)
        try:
            send_tones(frame_for(command), device=cfg.get("audio_out"))
        except LinkError as exc:
            raise LinkError(f"boot TX failed: {exc}") from exc
        expected = EXPECTED_ACKS[command]
        try:
            heard = listen_until(wait_s, expected, device=cfg.get("audio_in"))
        except LinkError as exc:
            return {"heard": None, "others": [], "waited_s": 0.0, "listen_error": str(exc)}
        names = list(heard["commands"])
        first = next((name for name in names if name in expected), None)
        others = list(names)
        if first is not None:
            others.remove(first)
        return {"heard": first, "others": others, "waited_s": heard["seconds"]}

    def wol(self):
        from ..drivers.wol import WolError, wake
        from .link import _link_config

        mac = _link_config(self.config_root).get("wol_mac")
        if not mac:
            return "no wol_mac configured; relying on plug power"
        try:
            return f"{wake(mac)} magic packets sent"
        except WolError as exc:
            raise RuntimeError(f"wol failed: {exc}") from exc


def _boot_jobs(request):
    return request.app.state.__dict__.setdefault("boot_jobs", {})


def _boot_stops(request):
    return request.app.state.__dict__.setdefault("boot_stops", {})


def _job_snapshot(job):
    return {**job, "phases": list(job["phases"]), "running": job["state"] in RUNNING}


def _run_boot_thread(request, studio_id):
    jobs, stops = _boot_jobs(request), _boot_stops(request)
    job = jobs.get(studio_id)
    stop = stops.get(studio_id)
    if job is None or stop is None:
        return

    def obs_set(scene):
        found = _studio_obs(request, studio_id)
        if found is None:
            return False, f"obs not configured for studio {studio_id} (studios.local/obs.json)"
        module, safe = found
        try:
            result = module.switch_scene(scene, safe)
        except Exception as exc:  # noqa: BLE001 - driver faults read as a failed cut
            return False, str(exc)
        finally:
            module.close()
        return bool(result.ok), result.error or ""

    def collect_set(collection):
        found = _studio_obs(request, studio_id)
        if found is None:
            return False, f"obs not configured for studio {studio_id} (studios.local/obs.json)"
        module, _safe = found
        try:
            result = module.set_collection(collection)
        except Exception as exc:  # noqa: BLE001 - driver faults read as a failed cut
            return False, str(exc)
        finally:
            module.close()
        return bool(result.ok), result.error or ""

    log.info("obs boot job running", extra={"fields": {"studio": studio_id, "job": job["id"]}})
    run_boot(job, _BootLink(request.app.state.config_root), obs_set, stop=stop, collect_set=collect_set)
    log.info("obs boot job ended", extra={"fields": {"studio": studio_id, "job": job["id"], "state": job["state"]}})


def boot_try_start(request, studio_id, scene=None, collection=None, target="workstation"):
    """Start the studio's boot job, or return the running one.

    Shared by the boot endpoint (which 409s on a running job), zone-On,
    and mode auto-OBS: those attach to the running job instead of failing.
    Returns (job snapshot, started_this_call). Unknown targets raise
    ValueError (the endpoint maps it to 422).
    """
    try:
        command = OBS_TARGETS[target]
    except (KeyError, TypeError):
        raise ValueError(f"unknown obs boot target {target!r} (want one of {sorted(OBS_TARGETS)})") from None
    jobs, stops = _boot_jobs(request), _boot_stops(request)
    current = jobs.get(studio_id)
    if current is not None and current["state"] in RUNNING:
        return _job_snapshot(current), False
    job = new_job(studio_id, scene, collection, obs_command=command)
    job["target"] = target
    stop = threading.Event()
    jobs[studio_id] = job
    stops[studio_id] = stop
    thread = threading.Thread(target=_run_boot_thread, args=(request, studio_id), daemon=True)
    thread.start()
    return _job_snapshot(job), True


@router.post("/api/studios/{studio_id}/obs/boot")
def obs_boot_start(studio_id: str, body: BootBody, request: Request):
    """Boot the main PC's OBS over the audio wire (async job, poll status).

    Pings until the listener answers, sends the seat's launch tone
    ("obs" for workstation, "obs_bench" for testbench), waits for
    obs_ready, then cuts to collection (when named) and scene (default
    Face Full View). One job per studio; 409 while one runs.
    """
    _registry_or_404(request, studio_id)
    try:
        job, started = boot_try_start(request, studio_id, body.scene, body.collection, body.target)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not started:
        raise HTTPException(status_code=409, detail=f"obs boot already running (job {job['id']})")
    return {"ok": True, "job": job}


@router.get("/api/studios/{studio_id}/obs/boot/status")
def obs_boot_status(studio_id: str, request: Request):
    """The studio's boot job (404 when none has ever run)."""
    _registry_or_404(request, studio_id)
    job = _boot_jobs(request).get(studio_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"no obs boot job for studio {studio_id}")
    return {"job": _job_snapshot(job)}


@router.post("/api/studios/{studio_id}/obs/boot/stop")
def obs_boot_stop(studio_id: str, request: Request):
    """Stop the studio's boot job (takes effect at the next window edge)."""
    _registry_or_404(request, studio_id)
    jobs, stops = _boot_jobs(request), _boot_stops(request)
    job = jobs.get(studio_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"no obs boot job for studio {studio_id}")
    stop = stops.get(studio_id)
    if stop is not None:
        stop.set()
    return {"ok": True, "job": _job_snapshot(job)}

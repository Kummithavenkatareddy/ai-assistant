"""
Canonical test fixtures for the ai-assistant test suite.
Provides isolated database instances, mock LLM providers, and environment isolation.
"""

import gc
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import pytest

# Ensure workspace root is always in sys.path
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_COLLECTION_TEMP_DIR: str | None = None
_SET_TESTING_ON_COLLECT = False
_SET_DATA_DIR_ON_COLLECT = False


def _has_isolated_storage_env() -> bool:
    return any(
        os.environ.get(k, "").strip()
        for k in ("SAM_DATABASE_PATH", "SAM_MEMORY_DATABASE_PATH", "SAM_CONTACTS_DATABASE_PATH", "SAM_DATA_DIR")
    )


def _ensure_collection_time_isolation() -> str:
    """Enforces isolated SAM_DATA_DIR and TESTING=1 before pytest collection imports run."""
    global _COLLECTION_TEMP_DIR, _SET_TESTING_ON_COLLECT, _SET_DATA_DIR_ON_COLLECT
    if not os.environ.get("TESTING", "").strip():
        os.environ["TESTING"] = "1"
        _SET_TESTING_ON_COLLECT = True
    if not _has_isolated_storage_env():
        if _COLLECTION_TEMP_DIR is None:
            _COLLECTION_TEMP_DIR = tempfile.mkdtemp(prefix="sam_pytest_collect_")
        os.environ["SAM_DATA_DIR"] = _COLLECTION_TEMP_DIR
        _SET_DATA_DIR_ON_COLLECT = True
    return _COLLECTION_TEMP_DIR or os.environ.get("SAM_DATA_DIR", "")


_ensure_collection_time_isolation()


def pytest_configure(config):
    """Guarantees isolated test storage during collection prior to fixture setup."""
    _ensure_collection_time_isolation()


def pytest_unconfigure(config):
    """Cleans up collection-time temporary directories and cached in-memory SQLite connections."""
    global _COLLECTION_TEMP_DIR, _SET_TESTING_ON_COLLECT, _SET_DATA_DIR_ON_COLLECT
    try:
        from persistence.database import reset_in_memory_connections
        reset_in_memory_connections()
    except Exception:
        pass
    if _SET_DATA_DIR_ON_COLLECT and _COLLECTION_TEMP_DIR and os.environ.get("SAM_DATA_DIR") == _COLLECTION_TEMP_DIR:
        os.environ.pop("SAM_DATA_DIR", None)
    if _SET_TESTING_ON_COLLECT and os.environ.get("TESTING") == "1":
        os.environ.pop("TESTING", None)
    if _COLLECTION_TEMP_DIR:
        shutil.rmtree(_COLLECTION_TEMP_DIR, ignore_errors=True)
    _COLLECTION_TEMP_DIR = None
    _SET_TESTING_ON_COLLECT = False
    _SET_DATA_DIR_ON_COLLECT = False


@pytest.fixture(scope="session")
def _session_isolated_data_dir(tmp_path_factory):
    """Provides a session-scoped fallback SAM_DATA_DIR so pytest never falls back to repo database/."""
    return tmp_path_factory.mktemp("sam_pytest_data")


def _cleanup_test_singletons() -> None:
    """Reset module-level singletons already imported in sys.modules after each test."""
    for mod_name in ("orchestration.orchestrator",):
        orch_mod = sys.modules.get(mod_name)
        if orch_mod is not None:
            inst = getattr(orch_mod, "_orchestrator_instance", None)
            if inst is not None:
                sched = getattr(inst, "_scheduler", None)
                if sched is not None and hasattr(sched, "shutdown"):
                    try:
                        sched.shutdown(wait=True)
                    except Exception:
                        pass
            reset_fn = getattr(orch_mod, "reset_orchestrator", None)
            if callable(reset_fn):
                reset_fn()

    tcl_mod = sys.modules.get("execution.tools.calling_layer")
    if tcl_mod is not None:
        reset_tcl = getattr(tcl_mod, "reset_tool_calling_layer", None)
        if callable(reset_tcl):
            reset_tcl()

    treg_mod = sys.modules.get("execution.tools.registry")
    if treg_mod is not None:
        reset_treg = getattr(treg_mod, "reset_tool_registry", None)
        if callable(reset_treg):
            reset_treg()

    for agent_mod_name, setter_name in (
        ("agents.main_agent", "set_main_agent"),
        ("agents.planner_agent", "set_planner_agent"),
        ("agents.execution_agent", "set_execution_agent"),
        ("agents.verifier_agent", "set_verifier_agent"),
    ):
        a_mod = sys.modules.get(agent_mod_name)
        if a_mod is not None:
            setter = getattr(a_mod, setter_name, None)
            if callable(setter):
                setter(None)

    for _uip_name in ("interaction.input_pipeline",):
        uip_mod = sys.modules.get(_uip_name)
        if uip_mod is not None:
            reset_uip = getattr(uip_mod, "reset_unified_pipeline", None)
            if callable(reset_uip):
                reset_uip()

    boot_mod = sys.modules.get("bootstrap.composition")
    if boot_mod is not None:
        reset_rt = getattr(boot_mod, "reset_runtime", None)
        if callable(reset_rt):
            reset_rt()

    conc_mod = sys.modules.get("agents._concurrency")
    if conc_mod is not None:
        reset_runner = getattr(conc_mod, "reset_agent_call_runner", None)
        if callable(reset_runner):
            reset_runner(wait=False)

    for tss_mod_name in ("persistence.task_state_store",):
        tss_mod = sys.modules.get(tss_mod_name)
        if tss_mod is not None:
            tss_cls = getattr(tss_mod, "TaskStateStore", None)
            if tss_cls is not None and hasattr(tss_cls, "set_instance"):
                tss_cls.set_instance(None)

    pim_mod = sys.modules.get("interaction.pending.pending_interaction")
    if pim_mod is not None:
        pim_cls = getattr(pim_mod, "PendingInteractionManager", None)
        if pim_cls is not None:
            pim_cls._instance = None

    cm_mod = sys.modules.get("interaction.pending.confirmation_manager")
    if cm_mod is not None:
        reset_cm = getattr(cm_mod, "reset_confirmation_manager", None)
        if callable(reset_cm):
            reset_cm(None)

    sm_mod = sys.modules.get("interaction.sessions.manager")
    if sm_mod is not None:
        reset_sm = getattr(sm_mod, "reset_session_manager", None)
        if callable(reset_sm):
            reset_sm()

    for _mod_name, _fn_name in (
        ("interaction.context.manager", "reset_context_manager"),
        ("interaction.conversation.manager", "reset_conversation_manager"),
        ("interaction.routing.layer1_router", "reset_layer1_intent_router"),
        ("interaction.routing.laya_classifier", "reset_laya_classifier"),
        ("interaction.routing.pending_resolver", "reset_pending_interaction_resolver"),
        ("services.audio.audio_input_runtime", "reset_audio_input_runtime"),
        ("interaction.voice", "reset_voice_singletons"),
        ("memory", "reset_memory_singletons"),
        ("memory.episodic_memory", "allow_episodic_background"),
    ):
        _m = sys.modules.get(_mod_name)
        if _m is not None:
            _fn = getattr(_m, _fn_name, None)
            if callable(_fn):
                try:
                    _fn()
                except Exception:
                    pass

    am_mod = sys.modules.get("security.approval_manager")
    if am_mod is not None:
        reset_am = getattr(am_mod, "reset_approval_manager", None)
        if callable(reset_am):
            reset_am(None)

    cap_mod = sys.modules.get("security.capability")
    if cap_mod is not None:
        reset_cap = getattr(cap_mod, "reset_capability_signer", None)
        if callable(reset_cap):
            reset_cap(None)

    for ev_mod_name in ("events.bus",):
        ev_mod = sys.modules.get(ev_mod_name)
        if ev_mod is not None:
            reset_eb = getattr(ev_mod, "reset_event_bus", None)
            if callable(reset_eb):
                reset_eb()

    for st_mod_name in ("events.state",):
        st_mod = sys.modules.get(st_mod_name)
        if st_mod is not None:
            reset_st = getattr(st_mod, "reset_runtime_state", None)
            if callable(reset_st):
                reset_st()

    tel_mod = sys.modules.get("events.telemetry")
    if tel_mod is not None:
        reset_tel = getattr(tel_mod, "reset_telemetry_collector", None)
        if callable(reset_tel):
            reset_tel()

    ws_mod = sys.modules.get("server.ws")
    if ws_mod is not None:
        mgr = getattr(ws_mod, "ws_manager", None)
        if mgr is not None and hasattr(mgr, "clear_subscriptions"):
            try:
                mgr.clear_subscriptions()
            except Exception:
                pass

    db_mod = sys.modules.get("persistence.database")
    if db_mod is not None:
        reset_db = getattr(db_mod, "reset_in_memory_connections", None)
        if callable(reset_db):
            reset_db()

    sp_mod = sys.modules.get("capabilities.spotify.driver")
    if sp_mod is not None:
        drv = getattr(sp_mod, "SpotifyDriver", None)
        if drv is not None and callable(getattr(drv, "set_selected_result", None)):
            drv.set_selected_result(None)

    gc.collect()


@pytest.fixture(autouse=True)
def isolate_env(monkeypatch, request, _session_isolated_data_dir):
    """Isolate environment variables, reset singletons, and fail fast on unintended external side effects."""
    monkeypatch.setenv("TESTING", "1")
    if not _has_isolated_storage_env():
        monkeypatch.setenv("SAM_DATA_DIR", str(_session_isolated_data_dir))

    markers = {m.name for m in request.node.iter_markers()}

    if "live_llm" not in markers:
        try:
            import providers.llm.gateway as _gw
            import providers.llm.factory as _llm_factory

            _orig_generate_chat = getattr(_gw, "generate_chat", None)

            def _blocked_generate_chat(*args, **kwargs):
                tok = kwargs.get("cancellation_token")
                if tok is not None and getattr(tok, "is_cancelled", False) and callable(_orig_generate_chat):
                    return _orig_generate_chat(*args, **kwargs)
                raise RuntimeError(
                    "Unmocked live LLM call blocked in offline pytest run. "
                    "Use TestModel/SamGatewayModel(mock_inference=...), patch generate_chat, or mark @pytest.mark.live_llm."
                )

            def _blocked_get_provider(*args, **kwargs):
                raise RuntimeError(
                    "Unmocked live LLM provider call blocked in offline pytest run. "
                    "Mock get_provider/generate_chat or mark @pytest.mark.live_llm."
                )

            monkeypatch.setattr(_gw, "generate_chat", _blocked_generate_chat)
            monkeypatch.setattr(_gw, "generate_embeddings", lambda *a, **kw: [0.0] * 768)
            monkeypatch.setattr(_llm_factory, "get_provider", _blocked_get_provider)
        except Exception:
            pass

    if "live_app" not in markers and "hardware" not in markers:
        try:
            import capabilities.browser.drivers.chrome_cdp_manager as _cdp

            def _blocked_chrome_launch(*args, **kwargs):
                raise RuntimeError(
                    "Live Chrome launch blocked in offline pytest run. "
                    "Use TestBrowserObservationProvider, mock CDP, or mark @pytest.mark.live_app."
                )

            def _blocked_probe_cdp(*args, **kwargs):
                return None

            monkeypatch.setattr(_cdp, "_launch_chrome_with_cdp", _blocked_chrome_launch)
            monkeypatch.setattr(_cdp, "_probe_cdp", _blocked_probe_cdp)
            monkeypatch.setattr(_cdp, "_is_chrome_running", lambda *a, **kw: False)
        except Exception:
            pass

    if "live_llm" not in markers and "hardware" not in markers and "benchmark" not in markers:
        # Prevent deterministic tests from loading Laya PyTorch weights or Kokoro ONNX models
        try:
            import interaction.routing.laya_classifier as _laya_mod

            def _offline_laya_init(self, force_reload: bool = False) -> bool:
                with self._lock:
                    if self._is_loaded and not force_reload:
                        return True
                    self._agent = None
                    self._is_loaded = False
                    self._load_error = "Offline test fixture: Laya model loading disabled"
                    return False

            monkeypatch.setattr(_laya_mod.LayaIntentClassifier, "initialize", _offline_laya_init)
        except Exception:
            pass

        try:
            import interaction.voice.tts as _tts_mod
            import numpy as _np

            class _OfflineFakeKokoro:
                def get_voices(self):
                    return ["af_heart"]

                def create(self, text, voice="af_heart", speed=1.0, lang="en-us"):
                    return _np.zeros(480, dtype=_np.float32), 24000

            def _offline_ensure_kokoro(self) -> bool:
                with self._kokoro_lock:
                    if self._kokoro is not None:
                        return True
                    self._kokoro = _OfflineFakeKokoro()
                    self._available_voices = ["af_heart"]
                    return True

            monkeypatch.setattr(_tts_mod.TTSRuntime, "_ensure_kokoro", _offline_ensure_kokoro)
        except Exception:
            pass

    yield
    _cleanup_test_singletons()


@pytest.fixture
def temp_db(tmp_path):
    """Provides an isolated SQLite database path for testing memory and contacts."""
    db_path = str(tmp_path / "test_memory.db")
    return db_path


@pytest.fixture
def mock_speech():
    """Mock speech service for voice feedback assertions."""
    mock = MagicMock()
    mock.speak = MagicMock()
    mock.stop = MagicMock()
    return mock

"""Goldbach v3 control-plane package mounted underneath the preserved Goldbach web frontend."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import bridge, policy
from .router import ControlPlane, should_close_unread_body
from .store import PlatformStore, StoreError


def init_control_plane(
    state_dir: Path | str,
    *,
    desks: dict[str, Any],
    public_origin: str,
    catalogue_docs: dict[str, dict[str, Any]] | None = None,
    verified_imports_map: dict[str, str] | None = None,
    app_view: Any = None,
) -> ControlPlane:
    cp_dir = Path(state_dir) / "control-plane"
    store = PlatformStore(cp_dir, baseline_verified_imports=verified_imports_map)
    bridge.seed_tasks_from_desks(
        store,
        desks,
        catalogue_docs=catalogue_docs,
        verified_imports_map=verified_imports_map,
    )
    cp = ControlPlane(store, public_origin=public_origin, app_view=app_view)
    if app_view is not None and cp.dispatch_mode() == "v4" and cp.ci_v4_configured():
        try:
            queued_asms = bridge.enqueue_ready_legacy_assemblies(app_view, store)
            if queued_asms:
                cp.ci_v4_dispatcher.wake()
        except Exception:
            pass
    return cp


__all__ = [
    "ControlPlane",
    "PlatformStore",
    "StoreError",
    "bridge",
    "init_control_plane",
    "policy",
]

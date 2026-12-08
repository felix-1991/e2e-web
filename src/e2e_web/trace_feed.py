"""Non-mutating post-action semantic snapshots for step traces."""

from __future__ import annotations

import time
from typing import Any

from .browser_observation import enforce_observation_budget, walk_documents
from .shadow import ClosedRoots

TRACE_SCREEN_TIMEOUT_SECONDS = 1.0


def capture_trace_screen(
    engine: Any, *, detached_re: Any, timeout: float = TRACE_SCREEN_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """Read the post-action screen without replacing existing model refs."""
    try:
        page = engine.page
        if page.is_closed():
            return None
        end = time.monotonic() + min(timeout, TRACE_SCREEN_TIMEOUT_SECONDS)
        url = page.url
        documents = {page.main_frame: (url, engine._navigation_versions.get(page.main_frame, 0))}
        with ClosedRoots(page, engine.test_id_attribute) as roots:
            tree, title, frames, nodes, _scopes, _visited, truncated = walk_documents(
                engine, page, roots, documents=documents, semantic_end=end,
                detached_re=detached_re, publish_refs=False,
            )
        engine._remaining_ms(end)
        if page is not engine.page or any(
            frame.is_detached() or position != (frame.url, engine._navigation_versions.get(frame, 0))
            for frame, position in documents.items()
        ):
            return None
        screen = engine.redact_observation({
            "url": url, "title": title, "tree": tree, "frames": frames, "nodes": [], "tabs": [],
            "truncated": truncated, "node_count": len(nodes),
        })
        enforce_observation_budget(screen, engine.observation.max_bytes)
        screen.pop("nodes")
        screen.pop("tabs")
        return screen
    except Exception:
        return None

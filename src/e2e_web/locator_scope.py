"""Project a tracked selector inside its owning Playwright document."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .browser_elements import _bounded_playwright
from .errors import E2EError

_FRAME_VISIBILITY = """elements => elements.map(el => {
    const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
    if (semantic?.visible) return semantic.visible(el);
    const style = getComputedStyle(el);
    return style.visibility === 'visible' && el.getClientRects().length > 0;
})"""


@dataclass(frozen=True)
class Projection:
    engine: Any
    document: Any
    frame_hidden: bool = False
    frame_missing: bool = False

    def relative(self) -> Projection:
        # A nested Playwright selector is evaluated relative to its source
        # node. Its serialized selector must contain no frame transition.
        return replace(self, document=self.engine.page)


Scope = Callable[[Projection], Any]


def document_root(projection: Projection) -> Any:
    return projection.document


@dataclass(frozen=True)
class FrameHop:
    owner_scope: Scope
    selector: str


def project_document(engine: Any, frames: tuple[FrameHop, ...], *, end: float) -> Projection:
    projection = Projection(engine, engine.page)
    for hop in frames:
        owner = hop.owner_scope(projection).locator(hop.selector)
        shown = []
        if not projection.frame_missing:
            shown = _bounded_playwright(owner, "evaluate_all", _FRAME_VISIBILITY, None, end=end)
        if len(shown) > 1:
            raise E2EError("LOCATOR_AMBIGUOUS", "iframe selector matched multiple elements")
        projection = Projection(
            engine,
            owner.content_frame,
            frame_hidden=projection.frame_hidden or shown == [False],
            frame_missing=not shown,
        )
    return projection

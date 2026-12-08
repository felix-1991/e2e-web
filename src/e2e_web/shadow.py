"""Expose Chromium's real author-created closed roots to the in-page reader."""

from contextlib import ExitStack, suppress
import inspect
import time

from playwright.sync_api import CDPSession, Error as PlaywrightError

from ._playwright import _bounded_playwright
from .errors import E2EError, StepTimeout
from .semantics import init_script

_SAME_RENDERER = 'it is a part of the parent frame'
_UNSUPPORTED = 'CDP session is only available in Chromium'
_GROUP = 'e2e-web-shadow-roots'
_CDP_SEND_HAS_TIMEOUT = "timeout" in inspect.signature(CDPSession.send).parameters


def _closed_roots(node):
    stack = [node]
    while stack:
        node = stack.pop()
        stack.extend(node.get('children', ()))
        if document := node.get('contentDocument'):
            stack.append(document)
        for root in node.get('shadowRoots', ()):
            kind = root.get('shadowRootType')
            if kind == 'closed':
                yield root['backendNodeId']
            if kind in {'closed', 'open'}:
                stack.append(root)


def _detach(session):
    with suppress(PlaywrightError, StepTimeout):
        _bounded_playwright(session, "detach", end=time.monotonic() + 0.1)


class ClosedRoots:
    """Share one discovery per renderer within an observe or capture."""

    def __init__(self, page, attribute):
        self.page = page
        self.attribute = attribute
        browser = page.context.browser
        self.supported = browser is None or browser.browser_type.name == 'chromium'
        self.sessions = {}
        self.read = {}
        self.roots = {}
        self.resources = ExitStack()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.resources.close()

    def _session(self, frame, *, end):
        if frame in self.sessions:
            return self.sessions[frame]
        try:
            target = self.page if frame is self.page.main_frame else frame
            session = _bounded_playwright(self.page.context, "new_cdp_session", target, end=end)
        except PlaywrightError as exc:
            if _SAME_RENDERER in str(exc) and frame.parent_frame is not None:
                session = self._session(frame.parent_frame, end=end)
            elif _UNSUPPORTED.lower() in str(exc).lower():
                self.supported = False
                return None
            else:
                raise
        else:
            self.resources.callback(_detach, session)
        self.sessions[frame] = session
        return session

    @staticmethod
    def _check(end):
        if time.monotonic() >= end:
            raise StepTimeout('STEP_TIMEOUT', 'closed shadow discovery deadline elapsed')

    def prepare(self, frame, *, end, verify_masks=False):
        """Install the reader in each owning realm and register its connected roots."""
        if not self.supported:
            if verify_masks:
                raise E2EError(
                    "POLICY_DENIED",
                    "cannot verify closed-shadow masking on this borrowed non-Chromium page",
                )
            return False
        self._check(end)
        session = self._session(frame, end=end)
        if session is None:
            if verify_masks:
                raise E2EError(
                    "POLICY_DENIED",
                    "cannot verify closed-shadow masking on this borrowed page",
                )
            return False
        cache_key = (session, verify_masks)
        if cache_key in self.read:
            return self.read[cache_key]
        return self._discover(session, end=end, verify_masks=verify_masks)

    def _discover(self, session, *, end, verify_masks):
        tree = self._send(session, 'DOM.getDocument', {'depth': -1, 'pierce': True}, end=end)['root']
        self._check(end)
        ids = tuple(_closed_roots(tree))
        self.roots[session] = frozenset(ids)
        if not ids:
            self.read[session, verify_masks] = False
            return False
        # CDP resolves each root in its own main world, including same-process
        # iframes. It does not change shadowRoot, attachShadow or host markup.
        bootstrap = init_script(self.attribute)
        register = f"""function(verify) {{
            if (!this.host?.isConnected || this.mode !== 'closed') return null;
            if (!globalThis[Symbol.for('e2e.web.semantic.v1')]) {{ {bootstrap} }}
            const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
            semantic.registerClosedRoot(this);
            return verify && semantic.secureFields(this).length > 0;
        }}"""
        found_secure = False
        try:
            for backend in ids:
                self._check(end)
                object_id = self._send(session, 'DOM.resolveNode', {
                    'backendNodeId': backend, 'objectGroup': _GROUP,
                }, end=end)['object']['objectId']
                answer = self._send(session, 'Runtime.callFunctionOn', {
                    'objectId': object_id, 'functionDeclaration': register,
                    'arguments': [{'value': verify_masks}], 'returnByValue': True,
                }, end=end)
                if 'exceptionDetails' in answer:
                    raise E2EError('ACTION_FAILED', 'could not register a closed shadow root in its document')
                found_secure |= answer['result'].get('value') is True
        finally:
            with suppress(PlaywrightError, StepTimeout):
                self._send(session, 'Runtime.releaseObjectGroup', {'objectGroup': _GROUP}, end=end)
        self._check(end)
        self.read[session, verify_masks] = found_secure
        return found_secure

    @staticmethod
    def _send(session, method, params, *, end):
        if _CDP_SEND_HAS_TIMEOUT:
            timeout = max(1, (end - time.monotonic()) * 1000)
            return _bounded_playwright(session, "send", method, params, timeout=timeout, end=end)
        return _bounded_playwright(session, "send", method, params, end=end)

    def changed(self, *, end):
        """Discard pixels when the set of maskable roots changed during capture."""
        for session, previous in self.roots.items():
            self._check(end)
            tree = self._send(session, 'DOM.getDocument', {'depth': -1, 'pierce': True}, end=end)['root']
            if frozenset(_closed_roots(tree)) != previous:
                return True
        self._check(end)
        return False

"""Bounded structured observations and main-world closed shadow tracking."""

import json
from pathlib import Path
import time

from ._playwright import _bounded_playwright
from .errors import StepTimeout

_SEMANTIC_READER = Path(__file__).with_name("semantic.js").read_text(encoding="utf-8").strip()
_ACCNAME = Path(__file__).with_name("accname.js").read_text(encoding="utf-8").strip()


def init_script(test_id_attribute: str) -> str:
    return f"{_SEMANTIC_READER}({json.dumps(test_id_attribute)},\n{_ACCNAME}\n);"


SEMANTIC_INIT = init_script("data-testid")
SECURE_FIELD_SELECTOR = (
    'input[type=password i],[autocomplete~=current-password i],'
    '[autocomplete~=new-password i],[autocomplete~="one-time-code" i]'
)
E2E_PRIVATE_SELECTOR_SCRIPT = """(() => {
    const all = root => globalThis[Symbol.for('e2e.web.semantic.v1')]?.secureFields(root)
        ?? [root.documentElement || root];
    return {queryAll: all, query: root => all(root)[0]};
})()"""
def _selector(expression: str, fallback: str = "[]") -> str:
    return f"""(() => {{
        const all = (root, body) => {{
            const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
            return semantic ? ({expression}) : ({fallback});
        }};
        return {{queryAll: all, query: (root, body) => all(root, body)[0]}};
    }})()"""


SELECTOR_ENGINES = {
    "e2e_private": E2E_PRIVATE_SELECTOR_SCRIPT,
    "e2e-roots": _selector(
        """body === '' ? semantic.searchRoots(root) :
        semantic.query(root, body.startsWith('{') ? JSON.parse(body) : {by: 'css', value: body})""",
        fallback="body === '' ? [root] : []",
    ),
    "e2e-label": _selector("semantic.query(root, {...JSON.parse(body), by: 'label'})"),
    "e2e-shown": _selector("root.nodeType === 1 && semantic.renderedVisible(root) ? [root] : []"),
    "e2e-read": _selector("semantic.recordLocatorRead(root, JSON.parse(body))"),
}

READ_LOCATOR = "(el, token) => globalThis[Symbol.for('e2e.web.semantic.v1')]?.takeLocatorRead(el, token) ?? null"
DESCRIBE = "el => globalThis[Symbol.for('e2e.web.semantic.v1')].describe(el)"
FRAME_IDENTITY = "el => Object.fromEntries(['id','name','src','title'].map(k=>[k,el.getAttribute(k)||'']))"
VISIBLE = "el => globalThis[Symbol.for('e2e.web.semantic.v1')].visible(el)"
IN_ACTIVE_MODAL = "el => globalThis[Symbol.for('e2e.web.semantic.v1')]?.inActiveModal(el) ?? true"
FRAME_IDS = """frames => {
    const semantics = globalThis[Symbol.for('e2e.web.semantic.v1')];
    return Object.fromEntries(frames.flatMap((el, index) => {
        const id = semantics.idOf(el);
        return id === undefined ? [] : [[id, index]];
    }));
}"""
FRAME_INFO = f"""(el, parent) => ({{identity:({FRAME_IDENTITY})(el),
    space:globalThis[Symbol.for('e2e.web.semantic.v1')].frameSpace(el, parent)}})"""
ELEMENT_AT = "point => globalThis[Symbol.for('e2e.web.semantic.v1')].elementAt(point)"
FRAME_POINT = """(el, point) => {
    const box = globalThis[Symbol.for('e2e.web.semantic.v1')].frameBox(el);
    const x = point.x - box.x, y = point.y - box.y;
    return x >= 0 && y >= 0 && x < box.width && y < box.height ? {x:x/box.sx, y:y/box.sy} : null;
}"""
MATCHES_CONTEXT = "(el, context) => globalThis[Symbol.for('e2e.web.semantic.v1')].matchesContext(el, context)"
FOCUSED_ELEMENT = """() => globalThis[Symbol.for('e2e.web.semantic.v1')]?.focusedElement?.() ??
    document.activeElement"""
FOCUSED_INPUT = "el => globalThis[Symbol.for('e2e.web.semantic.v1')].focusedInput(el)"
CONTAINS = """(node, container) => {
    const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
    if (semantic) return node !== container && semantic.inside(node, container);
    const parent = el => el.assignedSlot || el.parentElement || el.getRootNode().host;
    for (let p = parent(node); p; p = parent(p)) {
        if (p === container) return true;
    }
    return false;
}"""
SCROLL_STATE = """element => {
    const el = element || document.scrollingElement;
    return [el.scrollLeft, el.scrollTop, el.scrollWidth, el.scrollHeight];
}"""
DESCENDANTS = f"(nodes, container) => nodes.flatMap((node, index) => ({CONTAINS})(node, container) ? [index] : [])"
SELECT_OPTIONS = r"""(el, {choices, batch}) => {
    const select = el.matches('select') ? el : el.closest('label')?.control;
    if (!(select instanceof HTMLSelectElement)) return {problem: 'not-select'};
    if (batch && !select.multiple) return {problem: 'not-multiple'};
    const options = Array.from(select.options);
    const normalize = text => text.trim().replace(/\s+/g, ' ');
    const selected = new Set();
    for (const choice of choices) {
        const field = 'label' in choice ? 'label' : Object.keys(choice)[0];
        const value = choice[field];
        const matches = field === 'index' ? options.slice(value, value + 1) :
            options.filter(option => (field === 'label' ? normalize(option.label) === normalize(value) : option.value === value) && (!('group' in choice) ||
                (option.parentElement?.tagName === 'OPTGROUP' &&
                 normalize(option.parentElement.label) === normalize(choice.group))));
        const offered = matches.filter(globalThis[Symbol.for('e2e.web.semantic.v1')].offeredOption);
        if (!offered.length && matches.length) return {problem: 'hidden'};
        if (!matches.length) return {problem: 'missing'};
        if (offered.length > 1) return {problem: 'ambiguous'};
        if (offered[0].matches(':disabled')) return {problem: 'disabled'};
        selected.add(offered[0]);
    }
    return {select, options: [...selected]};
}"""
CHECK_LABEL = "input => globalThis[Symbol.for('e2e.web.semantic.v1')].clickStandIn(input)"
FIELD_PURPOSE = """el => {
    const autocomplete = (el.getAttribute('autocomplete') || '').toLowerCase();
    if (el.type === 'password') return 'password';
    if (el.matches('[autocomplete~=current-password i],[autocomplete~=new-password i]')) return 'password';
    return autocomplete || 'none';
}"""
CHECK_STATE = "el => globalThis[Symbol.for('e2e.web.semantic.v1')].checkState(el)"
BLUR = """el => {
    const view = el.ownerDocument.defaultView;
    if (!el.isConnected || !view) return false;
    for (const type of [view.HTMLElement, view.SVGElement, view.MathMLElement]) {
        if (type && el instanceof type) {
            type.prototype.blur.call(el);
            break;
        }
    }
    return true;
}"""
FILE_INPUT = """el => {
    if (el.matches('input[type=file]')) return el;
    const input = el.closest('label')?.control;
    return input?.matches('input[type=file]') ? input : null;
}"""
NEXT_FRAME = """() => document.visibilityState === 'hidden' ? undefined
    : new Promise(resolve => requestAnimationFrame(() => setTimeout(resolve, 0)))"""
HIDE_CARET = """() => {
    const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
    if (semantic?.hideCaret) return semantic.hideCaret();
    if (typeof CSSStyleSheet === 'undefined' || !('adoptedStyleSheets' in document)) return () => {};
    const sheet = new CSSStyleSheet();
    sheet.replaceSync('input, textarea, [contenteditable] { caret-color: transparent !important; }');
    const adopted = [];
    const visit = root => {
        if (!('adoptedStyleSheets' in root)) return;
        adopted.push(root);
        root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
        for (const el of root.querySelectorAll('*')) if (el.shadowRoot) visit(el.shadowRoot);
    };
    visit(document);
    return () => {
        for (const root of adopted) {
            root.adoptedStyleSheets = root.adoptedStyleSheets.filter(other => other !== sheet);
        }
    };
}"""
SCROLLABLE_CONTAINER = """(el, {x, y}) => {
    const semantic = globalThis[Symbol.for('e2e.web.semantic.v1')];
    const parent = semantic?.flatParentOf ?? (node => node.assignedSlot || node.parentElement || node.getRootNode().host);
    const scrolls = (node, overflow, size, client) => /^(auto|scroll|overlay)$/.test(overflow) &&
        node[size] > node[client];
    const canScroll = node => {
        const style = getComputedStyle(node);
        return Boolean((y && scrolls(node, style.overflowY, 'scrollHeight', 'clientHeight')) ||
            (x && scrolls(node, style.overflowX, 'scrollWidth', 'clientWidth')));
    };
    if (canScroll(el)) return el;
    const box = el.getBoundingClientRect();
    const root = el.getRootNode();
    const hit = typeof root.elementFromPoint === 'function'
        ? root.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) : null;
    if (hit && (semantic ? semantic.inside(hit, el) : el.contains(hit))) {
        for (let node = hit; node && node !== el; node = parent(node)) {
            if (canScroll(node)) return node;
        }
    }
    for (let node = parent(el); node && node !== document.body && node !== document.documentElement; node = parent(node)) {
        if (canScroll(node)) return node;
    }
    return el;
}"""


def install(scope, *, timeout, test_id_attribute: str = "data-testid"):
    """Install the in-page reader and track subsequent attachShadow calls."""
    script = SEMANTIC_INIT if test_id_attribute == "data-testid" else init_script(test_id_attribute)
    scope.locator('html').evaluate('(el) => {' + script + '}', timeout=timeout * 1000)


def scan(scope, *, max_nodes, max_elements, timeout, root=None, replace=True, space=None, query_label=False,
         test_id_attribute: str = "data-testid"):
    end = time.monotonic() + timeout
    install(scope, timeout=timeout, test_id_attribute=test_id_attribute)
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise StepTimeout('STEP_TIMEOUT', 'semantic observation deadline elapsed')
    return scope.locator('html').evaluate(
        '(el, options) => globalThis[Symbol.for("e2e.web.semantic.v1")].scan(options)',
        dict(maxNodes=max_nodes, maxElements=max_elements, root=root, replace=replace, space=space,
             queryLabel=query_label), timeout=remaining * 1000)


def ancestors(node, nodes):
    """Walk the listed parents of a node in its document."""
    while parent := nodes.get(node.get('parent_id')):
        yield parent
        node = parent


def target_context(node, nodes):
    """Keep row identity, or use the nearest named form or component container."""
    parents = [parent for parent in ancestors(node, nodes) if parent['frame'] == node['frame']]
    for parent in parents:
        if parent['role'] in {'row', 'listitem'}:
            return parent
    return next((parent for parent in parents
                 if parent['role'] in {'article', 'form', 'group', 'region', 'dialog', 'alertdialog',
                                       'tabpanel', 'radiogroup', 'tablist', 'listbox', 'menu', 'menubar', 'treeitem'}
                 and (parent['name'] or parent['test_id'])), None)


def resolve(scope, node_id, *, timeout, searched=False):
    handle = scope.locator('html').evaluate_handle(
        '(el, {id, searched}) => globalThis[Symbol.for("e2e.web.semantic.v1")]?.resolve(id, searched) || null',
        dict(id=node_id, searched=searched), timeout=timeout * 1000)
    element = handle.as_element()
    if element is None:
        handle.dispose()
        return None
    return ElementTarget(element)


class ElementTarget:
    """Expose Locator-compatible calls on a resolved closed-root ElementHandle."""

    def __init__(self, handle):
        self.handle = handle

    def __getattr__(self, name):
        method = getattr(self.handle, 'type' if name == 'press_sequentially' else name)
        if name in {'evaluate', 'evaluate_handle', 'get_attribute', 'is_enabled', 'is_editable', 'is_visible', 'bounding_box'}:
            def call(*args, **kwargs):
                timeout = kwargs.pop('timeout', None)
                if timeout is None or timeout == 0:
                    return method(*args, **kwargs)
                if name in {'evaluate', 'evaluate_handle'} and len(args) == 1 and 'arg' not in kwargs:
                    args = (*args, None)
                return _bounded_playwright(self.handle, name, *args, end=time.monotonic() + timeout / 1000, **kwargs)
            return call
        return method

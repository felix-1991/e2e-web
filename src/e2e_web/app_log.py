"""Bounded application diagnostics from the pages owned by a web session."""

from collections import deque
from urllib.parse import urlsplit, urlunsplit

from ._utils import clean_diagnostic, truncate_utf8

_CONSOLE_LEVELS = {
    'assert': 'error', 'error': 'error', 'warning': 'warning', 'info': 'info', 'log': 'info',
}
_CANCELLED = {'net::ERR_ABORTED', 'NS_BINDING_ABORTED'}
_NO_PLACE = {'', 'about:blank', 'about:srcdoc'}
_LIMIT = 60
_TEXT_BYTES = 512


def _display_url(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return ''
    if parts.scheme not in {'http', 'https'}:
        return f'{parts.scheme}:' if parts.scheme else ''
    return urlunsplit((parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path, '', ''))


class AppLog:
    def __init__(self):
        self._entries = deque(maxlen=_LIMIT)
        self.cursor = 0
        self.redact = str

    def snapshot(self, *, after=0):
        return [dict(entry, text=truncate_utf8(self.redact(clean_diagnostic(entry['text'])), _TEXT_BYTES))
                for index, entry in self._entries if index > after]

    def _append(self, source, level, text):
        self.cursor += 1
        safe = self.redact(clean_diagnostic(text)).encode('utf-8', errors='replace').decode('utf-8')
        self._entries.append((self.cursor, dict(source=source, level=level,
                                               text=truncate_utf8(safe, _TEXT_BYTES))))

    def listeners(self):
        return (
            ('console', self._console),
            ('pageerror', self._page_error),
            ('requestfailed', self._request_failed),
            ('response', self._response),
        )

    def context_listeners(self):
        """Context-scoped listeners capturing workers and early popup traffic."""
        return (
            ('console', self._console),
            ('weberror', self._web_error),
            ('requestfailed', self._request_failed),
            ('response', self._response),
        )

    def _web_error(self, web_error):
        self._page_error(getattr(web_error, 'error', web_error))

    def _console(self, message):
        level = _CONSOLE_LEVELS.get(message.type)
        if level and not message.text.startswith('Failed to load resource:'):
            location = message.location
            url = _display_url(location.get('url') or '')
            suffix = f" (at {url}:{location['lineNumber'] + 1})" if url else ''
            self._append('console', level, message.text + suffix)

    def _page_error(self, error):
        text = str(error)
        stack = getattr(error, 'stack', None)
        if isinstance(stack, str):
            top = next((line.strip() for line in stack.splitlines() if line.strip().startswith('at ')), '')
            if top and top not in text:
                text = f'{text} {top}'
        self._append('error', 'error', text)

    def _request_failed(self, request):
        failure = request.failure or 'failed'
        if failure not in _CANCELLED and 'cancelled' not in failure.lower():
            self._append('network', 'error', f'{request.method} {_display_url(request.url)} {failure}')

    def record_navigation(self, url: str, *, background: bool = False, frame_name: str | None = None) -> None:
        """Record an app-initiated navigation (active tab, background tab, or subframe)."""
        if url in _NO_PLACE or url.startswith('data:'):
            return
        display = _display_url(url)
        if not display:
            return
        if frame_name is not None:
            label = f'frame "{frame_name}"' if frame_name else 'frame'
            self._append('navigation', 'info', f'{label} loaded {display}')
        elif background:
            self._append('navigation', 'info', f'a background tab navigated to {display}')
        else:
            self._append('navigation', 'info', f'navigated to {display}')

    def record_tab_opened(self, url: str) -> None:
        """Record a new tab opened by the app."""
        if url in _NO_PLACE:
            self._append('navigation', 'info', 'opened tab')
            return
        display = _display_url(url)
        self._append('navigation', 'info', f'opened tab {display}' if display else 'opened tab')

    def _response(self, response):
        if response.status < 400:
            return
        url = _display_url(response.url)
        try:
            path = urlsplit(response.url).path
        except ValueError:
            path = ''
        if response.status == 404 and path == '/favicon.ico':
            return
        level = 'error' if response.status >= 500 else 'warning'
        status_text = getattr(response, 'status_text', '') or ''
        suffix = f' {status_text}' if isinstance(status_text, str) and status_text.strip() else ''
        self._append('network', level, f'{response.request.method} {url} {response.status}{suffix}')

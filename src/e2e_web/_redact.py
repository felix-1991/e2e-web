"""Match secret spellings while preserving the surrounding text."""

import base64
import binascii
import html
import json
import re

MIN_SECRET_LENGTH = 6
_FRAGMENT_LENGTH = 8
_BASE64 = re.compile(r"[A-Za-z0-9+/_-]{8,}={0,2}")
_TOKEN = re.compile(
    r'\\\\(?:u[0-9a-f]{4}\\\\u[0-9a-f]{4}|u[0-9a-f]{4}|["\\/bfnrt])'
    r'|\\(?:u[0-9a-f]{4}\\u[0-9a-f]{4}|u[0-9a-f]{4}|["\\/bfnrt])'
    r'|&(?:#[0-9]{1,8}|#x[0-9a-f]{1,8}|[a-z][a-z0-9]{1,31});'
    r'|%(?:[cfde][0-9a-f](?:%[89ab][0-9a-f]){1,3}|[0-9a-f]{2})|""|\+',
    re.I,
)


def _key(text, *, decode=False):
    """Collapse whitespace and fold case, retaining source offsets for replacement."""
    chars, starts, ends = [], [], []

    def add(value, start, end):
        for char in value.casefold():
            if char.isspace():
                char = " "
                if chars and chars[-1] == " ":
                    ends[-1] = end
                    continue
            chars.append(char)
            starts.append(start)
            ends.append(end)

    cursor = 0
    for token in _TOKEN.finditer(text) if decode else ():
        for index in range(cursor, token.start()):
            add(text[index], index, index + 1)
        raw = token[0]
        if raw.startswith("\\\\"):
            try:
                decoded = json.loads('"' + raw[1:] + '"')
            except ValueError:
                decoded = raw
        elif raw.startswith("\\"):
            try:
                decoded = json.loads('"' + raw + '"')
            except ValueError:
                decoded = raw
        elif raw.startswith("%"):
            try:
                decoded = bytes.fromhex(raw.replace("%", "")).decode()
            except (ValueError, UnicodeError):
                decoded = raw
        elif raw.startswith("&"):
            decoded = html.unescape(raw)
        else:
            decoded = " " if raw == "+" else '"'
        for index, char in enumerate(decoded):
            start = token.start() + index if decoded == raw else token.start()
            finish = start + 1 if decoded == raw else token.end()
            add(char, start, finish)
        cursor = token.end()
    for index in range(cursor, len(text)):
        add(text[index], index, index + 1)
    return "".join(chars), starts, ends


class Redactor:
    def __init__(self, values):
        self.markers = tuple(dict.fromkeys(marker for _, marker in values))
        self.protected = re.compile("(" + "|".join(map(re.escape, self.markers)) + ")") if values else None
        self.fragments = {}
        self.values = {}
        self.literals = {}
        for raw, marker in sorted(values, key=lambda pair: -len(pair[0])):
            if len(raw) < MIN_SECRET_LENGTH:
                self.literals.setdefault(raw, marker)
                continue
            key = _key(raw)[0]
            self.values.setdefault(key, marker)
            if len(key.strip()) >= MIN_SECRET_LENGTH:
                self.values.setdefault(key.strip(), marker)
            for start in range(len(key) - _FRAGMENT_LENGTH + 1):
                self.fragments.setdefault(key[start:start + _FRAGMENT_LENGTH], marker)
        self.whole = self._pattern(self.values)
        self.literal = self._pattern(self.literals)

    @staticmethod
    def _pattern(values):
        return re.compile("|".join(map(re.escape, sorted(values, key=len, reverse=True)))) if values else None

    def _spans(self, text, *, cut, fragments):
        if self.literal:
            for match in self.literal.finditer(text):
                yield match.start(), match.end(), self.literals[match[0]]
        for decode in (False, True) if _TOKEN.search(text) else (False,):
            if not self.whole:
                break
            key, starts, ends = _key(text, decode=decode)
            for match in self.whole.finditer(key):
                yield starts[match.start()], ends[match.end() - 1], self.values[match[0]]
            if cut:
                for value, marker in self.values.items():
                    minimum = min(_FRAGMENT_LENGTH, (len(value) + 1) // 2)
                    for length in range(min(len(key), len(value) - 1), minimum - 1, -1):
                        if key.endswith(value[:length]):
                            yield starts[-length], len(text), marker
                            break
            if fragments and self.fragments:
                start = 0
                while start + _FRAGMENT_LENGTH <= len(key):
                    marker = self.fragments.get(key[start:start + _FRAGMENT_LENGTH])
                    if marker is None:
                        start += 1
                        continue
                    end = start + _FRAGMENT_LENGTH
                    while end < len(key) and key[end + 1 - _FRAGMENT_LENGTH:end + 1] in self.fragments:
                        end += 1
                    trim_start, trim_end = start, end
                    while trim_start < trim_end and key[trim_start] == " ":
                        trim_start += 1
                    while trim_end > trim_start and key[trim_end - 1] == " ":
                        trim_end -= 1
                    if trim_end > trim_start:
                        yield starts[trim_start], ends[trim_end - 1], marker
                    start = end

    def _encoded(self, text, *, cut):
        for match in _BASE64.finditer(text):
            run = match[0].rstrip("=")
            for offset in range(4):
                part = run[offset:]
                if len(part) % 4 == 1:
                    part = part[:-1]
                try:
                    decoded = base64.b64decode(part + "=" * (-len(part) % 4), altchars=b"-_").decode("utf-8", "replace")
                except (ValueError, binascii.Error):
                    continue
                for chunk in self.protected.split(decoded)[::2]:
                    hit = next(self._spans(chunk, cut=cut and match.end() == len(text), fragments=True), None)
                    if hit:
                        yield match.start(), match.end(), hit[2]
                        break
                else:
                    continue
                break

    def redact(self, text, *, cut=False, fragments=False):
        if not self.protected or not text:
            return text
        pieces = self.protected.split(text)
        for index in range(0, len(pieces), 2):
            piece = pieces[index]
            at_cut = cut and index == len(pieces) - 1
            spans = list(self._spans(piece, cut=at_cut, fragments=fragments))
            spans.extend(self._encoded(piece, cut=at_cut))
            if not spans:
                continue
            ordered = sorted(spans, key=lambda span: (span[0], -span[1]))
            out, cursor = [], 0
            start, end, marker = ordered[0]
            for next_start, next_end, next_marker in ordered[1:]:
                if next_start < end:
                    end = max(end, next_end)
                else:
                    out.extend((piece[cursor:start], marker))
                    cursor = end
                    start, end, marker = next_start, next_end, next_marker
            out.extend((piece[cursor:start], marker, piece[end:]))
            pieces[index] = "".join(out)
        return "".join(pieces)

    def hold_from(self, text: str) -> int:
        """Return the earliest index in ``text`` that could start an incomplete secret across stream chunks."""
        if not self.protected or not text:
            return len(text)
        max_len = max((len(v) for v in self.values), default=0)
        max_lit = max((len(v) for v in self.literals), default=0)
        window = max(max_len * 6, max_lit, _FRAGMENT_LENGTH * 2)
        return max(0, len(text) - window)


class StreamRedactor:
    """Incremental chunk-safe redactor preserving secrets split across streaming boundaries."""

    def __init__(self, redactor: Redactor | None, *, fragments: bool = False) -> None:
        self._redactor = redactor
        self._fragments = fragments
        self._buffer = ""

    def push(self, chunk: str) -> str:
        """Feed one chunk and return the safe already-redacted prefix."""
        if not chunk:
            return ""
        if self._redactor is None or not self._redactor.protected:
            return chunk
        combined = self._buffer + chunk
        split_at = self._redactor.hold_from(combined)
        if split_at <= 0:
            self._buffer = combined
            return ""
        prefix, self._buffer = combined[:split_at], combined[split_at:]
        return self._redactor.redact(prefix, fragments=self._fragments)

    def flush(self) -> str:
        """Redact and return any remaining buffered suffix."""
        if not self._buffer:
            return ""
        rest, self._buffer = self._buffer, ""
        if self._redactor is None or not self._redactor.protected:
            return rest
        return self._redactor.redact(rest, cut=True, fragments=self._fragments)

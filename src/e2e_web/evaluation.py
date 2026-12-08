"""Tamper-resistant JavaScript evaluation boundary for trusted page code."""

from __future__ import annotations

import json
from typing import Any

from ._utils import canonical
from .errors import E2EError

UNSET = object()

# Self-contained JSON encoder built from JS literal intrinsics before caller code runs,
# so pages that overwrite or delete JSON/Object/Array still return valid JSON safely.
_PAGE_VALUE_ENCODER = r"""(() => {
  const { getPrototypeOf, keys } = ({}).constructor;
  const objectPrototype = getPrototypeOf({});
  const { isArray } = ([]).constructor;
  const charCodeAt = ''.charCodeAt;
  const hex = '0123456789abcdef';
  const invalid = (reason) => ({ invalid: reason });
  const quote = (text) => {
    let out = '"';
    for (let i = 0; i < text.length; i++) {
      const code = charCodeAt.call(text, i);
      const escape = code === 34 || code === 92 || code < 32 || code === 0x2028 || code === 0x2029 || (code >= 0xd800 && code <= 0xdfff);
      out += escape ? `\\u${hex[code >> 12]}${hex[(code >> 8) & 15]}${hex[(code >> 4) & 15]}${hex[code & 15]}` : text[i];
    }
    return `${out}"`;
  };
  const ancestors = [];
  const encode = (value) => {
    if (value === null) return 'null';
    switch (typeof value) {
      case 'string':
        return quote(value);
      case 'boolean':
        return value ? 'true' : 'false';
      case 'number':
        if (value !== value || value === Infinity || value === -Infinity) throw invalid('contains a non-finite number');
        return `${value}`;
      case 'object':
        break;
      default:
        throw invalid(`must be JSON-safe, found ${typeof value}`);
    }
    const array = isArray(value);
    const prototype = getPrototypeOf(value);
    if (!array && prototype !== objectPrototype && prototype !== null) throw invalid('must be JSON-safe');
    for (let i = 0; i < ancestors.length; i++) {
      if (ancestors[i] === value) throw invalid('contains a cycle');
    }
    ancestors[ancestors.length] = value;
    let text = '';
    if (array) {
      for (let i = 0; i < value.length; i++) text += `${i === 0 ? '' : ','}${encode(value[i])}`;
      text = `[${text}]`;
    } else {
      const names = keys(value);
      for (let i = 0; i < names.length; i++) text += `${i === 0 ? '' : ','}${quote(names[i])}:${encode(value[names[i]])}`;
      text = `{${text}}`;
    }
    ancestors.length -= 1;
    return text;
  };
  return (root) => (root === undefined ? undefined : encode(root));
})()"""


def compile_evaluation(source: str, *, has_argument: bool) -> str:
    """Wrap one JS expression/function in a page-side error & JSON-encoding boundary."""
    if not isinstance(source, str) or not source.strip():
        raise E2EError("INVALID_ARGUMENT", "evaluate expression must be a non-empty JavaScript string")
    arg_expr = "arg" if has_argument else ""
    return (
        f"async (arg) => {{\n"
        f"  const encode = {_PAGE_VALUE_ENCODER};\n"
        f"  const report = (ok, key, text) => `{{\"ok\":${{ok}}${{text === undefined ? '' : `,\"${{key}}\":${{text}}`}}}}`;\n"
        f"  let value;\n"
        f"  try {{\n"
        f"    const expr = ({source}\n);\n"
        f"    value = await (typeof expr === 'function' ? expr({arg_expr}) : expr);\n"
        f"  }} catch (cause) {{\n"
        f"    let message;\n"
        f"    try {{\n"
        f"      message = typeof cause?.message === 'string' ? cause.message : `${{cause}}`;\n"
        f"    }} catch {{\n"
        f"      message = 'Page evaluation threw an unprintable value';\n"
        f"    }}\n"
        f"    return report(false, 'message', encode(message));\n"
        f"  }}\n"
        f"  try {{\n"
        f"    return report(true, 'value', encode(value));\n"
        f"  }} catch (cause) {{\n"
        f"    if (cause !== null && typeof cause === 'object' && typeof cause.invalid === 'string') {{\n"
        f"      return report(false, 'invalid', encode(cause.invalid));\n"
        f"    }}\n"
        f"    return '{{\"ok\":false,\"message\":\"evaluate result cannot be read\"}}';\n"
        f"  }}\n"
        f"}}"
    )


def decode_evaluation(text: Any) -> Any:
    """Decode the JSON report returned by ``compile_evaluation`` into a Python value or E2EError."""
    if not isinstance(text, str):
        raise E2EError("EVALUATE_FAILED", "page evaluation returned an unreadable result")
    try:
        report = json.loads(text)
    except ValueError:
        raise E2EError("EVALUATE_FAILED", "page evaluation returned an unreadable result") from None
    if not isinstance(report, dict) or not isinstance(report.get("ok"), bool):
        raise E2EError("EVALUATE_FAILED", "page evaluation returned a malformed report")
    if report["ok"]:
        return report.get("value")
    if isinstance(report.get("invalid"), str):
        raise E2EError("INVALID_ARGUMENT", f"evaluate result {report['invalid']}")
    return _raise_eval_failed(str(report.get("message") or "page evaluation failed"))


def _raise_eval_failed(message: str) -> Any:
    raise E2EError("EVALUATE_FAILED", message)


def validate_eval_argument(arg: Any) -> Any:
    """Verify that an evaluation argument is finite JSON data."""
    if arg is not UNSET:
        canonical(arg)
    return arg

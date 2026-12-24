"""Scripts that put code into Zoho's web editor and read it back.

Typing does not work: at a line break the editor's autocomplete inserts its own text. The editor is
CodeMirror, so the whole text is set at once. Tried in a real Creator account: functions and the
Deluge script of a form workflow.
"""

import base64
import re

# The one editor on screen. The element exists before the page is ready, and text set too early is
# lost or leaves the page stuck, so `place` waits until the content has stopped changing.
_FIND = """\
const sleep = ms => new Promise(r => setTimeout(r, ms));
const editors = () => [...document.querySelectorAll('.CodeMirror')].filter(e => e.CodeMirror && e.offsetParent);
const marks = () => document.querySelectorAll('.CodeMirror-lint-marker-error, .CodeMirror-lint-mark-error').length;
"""

_PLACE = """\
await (async () => {
%(find)s
const bytes = Uint8Array.from(atob('%(code)s'), c => c.charCodeAt(0));
const code = new TextDecoder().decode(bytes);
const name = '%(name)s';
let last = null, same = 0;
for (let i = 0; i < 40 && same < 3; i++) {
  await sleep(500);
  const found = editors();
  const text = found.length === 1 ? found[0].CodeMirror.getValue() : null;
  const ready = text !== null && (!name || text.includes(name));
  same = ready && text === last ? same + 1 : 0;
  last = text;
}
if (same < 3) return {placed: false, reason: 'no single editor is ready', editors: editors().length};
const cm = editors()[0].CodeMirror;
const bare = t => t.replace(/\\s+/g, '');
const now = bare(cm.getValue());
const empty = name ? /^[^{]*\\{\\}$/.test(now) : now === '';
if (!empty && now !== bare(code)) return {placed: false, reason: 'the editor already holds other code'};
cm.setValue(code);
await sleep(3000);
return {placed: true, lines: cm.lineCount(), errors: marks()};
})()"""

# The digits are spaced out because browser tools hide long strings that look like keys.
_READ = """\
await (async () => {
%(find)s
const found = editors();
if (found.length !== 1) return {read: false, editors: found.length};
const text = found[0].CodeMirror.getValue().replace(/\\s+/g, '');
const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
const hex = [...new Uint8Array(hash)].map(b => b.toString(16).padStart(2, '0')).join('');
return {read: true, fingerprint: hex.slice(0, 16).split('').join(' '), errors: marks()};
})()"""


def is_function(code: str, name: str) -> bool:
    """Whether the code has a header line such as `void name(int id)`. Without one it is the script
    of a workflow."""
    return bool(re.match(rf"\s*[A-Za-z][\w:]*\s+(?:\w+\.)?{re.escape(name)}\s*\(", code))


def place_script(code: str, name: str) -> str:
    encoded = base64.b64encode(code.encode("utf-8")).decode("ascii")
    shown = name if is_function(code, name) else ""
    if not re.fullmatch(r"\w*", shown):
        raise ValueError(f"not a function name: {name!r}")
    return _PLACE % {"find": _FIND, "code": encoded, "name": shown}


def read_script() -> str:
    return _READ % {"find": _FIND}

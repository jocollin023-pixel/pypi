"""Translations from .po files, without GNU gettext.

The hub is translated with ordinary gettext catalogs: locale/<lang>/LC_MESSAGES/django.po is the only file
translators edit. Django reads compiled .mo files, so this module

* reads and writes .po files (``read_po`` / ``write_po``),
* compiles them to .mo (``compile_po``; done automatically at startup, see ``compile_all``),
* finds every translatable string in the templates, Python code and scripts (t("...") in static/js) (``extract``), for ``manage.py makepo``.

GNU gettext (xgettext, msgfmt) is not needed, so this works on an offline Windows server.
"""
import ast
import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings

PO_NAME = "django.po"
PLURAL_FORMS = {
    "ru": "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2);",
}
# gettext functions whose string arguments are messages. faq_text marks the default FAQ texts, which the
# database stores stripped; their msgids are stripped too so the stored text finds its translation.
PY_FUNCTIONS = {
    "_": ("msgid",), "gettext": ("msgid",), "gettext_lazy": ("msgid",), "gettext_noop": ("msgid",),
    "ngettext": ("msgid", "plural"), "ngettext_lazy": ("msgid", "plural"),
    "pgettext": ("context", "msgid"), "pgettext_lazy": ("context", "msgid"),
    "npgettext": ("context", "msgid", "plural"), "npgettext_lazy": ("context", "msgid", "plural"),
    "faq_text": ("msgid",),
}


@dataclass
class Entry:
    msgid: str
    msgstr: str = ""
    plural: str = ""                 # msgid_plural
    plurals: list = field(default_factory=list)   # msgstr[n]
    context: str = ""                # msgctxt
    refs: list = field(default_factory=list)      # "#: file:line"
    flags: set = field(default_factory=set)       # "#, fuzzy, python-format"
    comments: list = field(default_factory=list)  # "# translator comments"
    obsolete: bool = False

    @property
    def key(self):
        return (self.context, self.msgid)

    @property
    def translated(self):
        if "fuzzy" in self.flags:
            return False
        return all(self.plurals) and bool(self.plurals) if self.plural else bool(self.msgstr)


# --------------------------------------------------------------------------- .po files

def _unquote(s):
    s = s.strip()
    if not (len(s) >= 2 and s[0] == s[-1] == '"'):
        raise ValueError(f"expected a quoted string: {s!r}")
    out, i, body = [], 0, s[1:-1]
    escapes = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            out.append(escapes.get(body[i + 1], body[i + 1]))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t").replace("\r", "\\r") \
        .replace("\n", "\\n") + '"'


def read_po(path):
    """Returns (header Entry or None, [Entry]) in file order. A comment, msgctxt or msgid that comes after a
    msgstr starts the next entry."""
    entries, cur, last, has_str = [], Entry(msgid=None), None, False

    def finish():
        nonlocal cur, last, has_str
        if cur.msgid is not None:
            entries.append(cur)
        cur, last, has_str = Entry(msgid=None), None, False

    for lineno, raw in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        obsolete = line.startswith("#~")
        if obsolete:
            line = line[2:].strip()
        if not line:
            continue
        try:
            keyword, _, rest = line.partition(" ")
            if line.startswith("#"):
                if has_str:
                    finish()
                if line.startswith("#:"):
                    cur.refs.extend(line[2:].split())
                elif line.startswith("#,"):
                    cur.flags.update(f.strip() for f in line[2:].split(",") if f.strip())
                elif not (line.startswith("#.") or line.startswith("#|")):
                    cur.comments.append(line[1:].strip())
                continue
            if line.startswith('"'):          # continuation of the previous string
                value = _unquote(line)
                if last == "msgctxt":
                    cur.context += value
                elif last == "msgid":
                    cur.msgid += value
                elif last == "msgid_plural":
                    cur.plural += value
                elif last == "msgstr":
                    cur.msgstr += value
                elif last and last.startswith("msgstr["):
                    cur.plurals[int(last[7:-1])] += value
                else:
                    raise ValueError("string without a keyword")
                continue
            if keyword in ("msgctxt", "msgid") and has_str:
                finish()
            value = _unquote(rest)
            cur.obsolete = cur.obsolete or obsolete
            if keyword == "msgctxt":
                cur.context = value
            elif keyword == "msgid":
                cur.msgid = value
            elif keyword == "msgid_plural":
                cur.plural = value
            elif keyword == "msgstr":
                cur.msgstr, has_str = value, True
            elif keyword.startswith("msgstr["):
                n = int(keyword[7:-1])
                while len(cur.plurals) <= n:
                    cur.plurals.append("")
                cur.plurals[n], has_str = value, True
            else:
                raise ValueError(f"unknown keyword {keyword}")
            last = keyword
        except ValueError as exc:
            raise ValueError(f"{path}:{lineno}: {exc}") from None
    finish()
    header = next((e for e in entries if e.msgid == "" and not e.context), None)
    return header, [e for e in entries if e is not header]


def _write_string(out, keyword, value):
    if "\n" in value[:-1]:
        out.append(f'{keyword} ""')
        parts = value.split("\n")
        for i, p in enumerate(parts):
            piece = p + ("\n" if i < len(parts) - 1 else "")
            if piece:
                out.append(_quote(piece))
    else:
        out.append(f"{keyword} {_quote(value)}")


def write_po(path, header, entries):
    out = []
    if header is not None:
        out += [f"# {c}" for c in header.comments]
        if header.flags:
            out.append("#, " + ", ".join(sorted(header.flags)))
        _write_string(out, "msgid", "")
        _write_string(out, "msgstr", header.msgstr)
        out.append("")
    for e in entries:
        lines = []
        lines += [f"# {c}" for c in e.comments]
        if e.refs:
            line = "#:"
            for ref in e.refs:
                if len(line) + len(ref) > 78 and line != "#:":
                    lines.append(line)
                    line = "#:"
                line += " " + ref
            lines.append(line)
        if e.flags:
            lines.append("#, " + ", ".join(sorted(e.flags)))
        body = []
        if e.context:
            _write_string(body, "msgctxt", e.context)
        _write_string(body, "msgid", e.msgid)
        if e.plural:
            _write_string(body, "msgid_plural", e.plural)
            for n, s in enumerate(e.plurals):
                _write_string(body, f"msgstr[{n}]", s)
        else:
            _write_string(body, "msgstr", e.msgstr)
        if e.obsolete:
            body = ["#~ " + b for b in body]
        out += lines + body + [""]
    Path(path).write_text("\n".join(out), encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------- .mo files

def compile_po(po_path, mo_path):
    """Write the GNU .mo file for a .po file. Untranslated, fuzzy and obsolete entries are left out (gettext
    then shows the English text). Returns the number of translated messages."""
    header, entries = read_po(po_path)
    catalog = {}
    if header is not None:
        catalog[""] = header.msgstr
    for e in entries:
        if e.obsolete or not e.translated:
            continue
        key = (e.context + "\x04" if e.context else "") + e.msgid
        if e.plural:
            catalog[key + "\x00" + e.plural] = "\x00".join(e.plurals)
        else:
            catalog[key] = e.msgstr
    keys = sorted(catalog, key=lambda k: k.encode("utf-8"))
    ids = [k.encode("utf-8") for k in keys]
    strs = [catalog[k].encode("utf-8") for k in keys]
    n = len(keys)
    start = 7 * 4 + 16 * n           # header, two tables of (length, offset)
    id_blob, str_blob, id_table, str_table = b"", b"", [], []
    for b in ids:
        id_table.append((len(b), start + len(id_blob)))
        id_blob += b + b"\0"
    str_start = start + len(id_blob)
    for b in strs:
        str_table.append((len(b), str_start + len(str_blob)))
        str_blob += b + b"\0"
    data = struct.pack("<7I", 0x950412DE, 0, n, 7 * 4, 7 * 4 + 8 * n, 0, 0)
    data += b"".join(struct.pack("<2I", *t) for t in id_table)
    data += b"".join(struct.pack("<2I", *t) for t in str_table)
    data += id_blob + str_blob
    Path(mo_path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(mo_path) + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(mo_path)
    return n - (1 if header is not None else 0)


def catalogs():
    """[(language, po path)] for every django.po under LOCALE_PATHS."""
    found = []
    for base in settings.LOCALE_PATHS:
        for po in sorted(Path(base).glob(f"*/LC_MESSAGES/{PO_NAME}")):
            found.append((po.parent.parent.name, po))
    return found


def compile_all(force=False):
    """Compile every .po whose .mo is missing or older. Returns [(language, messages compiled)]."""
    done = []
    for lang, po in catalogs():
        mo = po.with_suffix(".mo")
        if force or not mo.exists() or mo.stat().st_mtime < po.stat().st_mtime:
            done.append((lang, compile_po(po, mo)))
    return done


# --------------------------------------------------------------------------- finding messages

@dataclass
class Found:
    msgid: str
    plural: str = ""
    context: str = ""
    refs: list = field(default_factory=list)
    python_format: bool = False


def _add(found, msgid, ref, plural="", context="", python_format=False):
    if not msgid:
        return
    key = (context, msgid)
    item = found.get(key)
    if item is None:
        item = found[key] = Found(msgid=msgid, plural=plural, context=context)
    item.plural = item.plural or plural
    item.python_format = item.python_format or python_format
    if ref not in item.refs:
        item.refs.append(ref)


def _python_messages(path, rel, found):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else \
            node.func.attr if isinstance(node.func, ast.Attribute) else None
        roles = PY_FUNCTIONS.get(name)
        if not roles or len(node.args) < len(roles):
            continue
        values = {}
        for role, arg in zip(roles, node.args):
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                values = None
                break
            values[role] = arg.value
        if not values:
            continue
        msgid = values["msgid"].strip() if name == "faq_text" else values["msgid"]
        _add(found, msgid, f"{rel}:{node.lineno}", values.get("plural", ""), values.get("context", ""),
             python_format="%(" in msgid or "%s" in msgid)


def _template_messages(path, rel, found):
    from django.template import Engine
    from django.templatetags.i18n import BlockTranslateNode, TranslateNode

    engine = Engine.get_default()
    source = Path(path).read_text(encoding="utf-8")
    template = engine.from_string(source)
    # _("...") in variables and filter arguments, e.g. {{ value|default:_("none") }}
    for m in re.finditer(r"""\b_\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*\)""", source):
        _add(found, m.group(1) if m.group(1) is not None else m.group(2), f"{rel}:{source.count(chr(10), 0, m.start()) + 1}")
    nodes = template.nodelist.get_nodes_by_type(TranslateNode) + \
        template.nodelist.get_nodes_by_type(BlockTranslateNode)
    for node in nodes:
        line = getattr(node, "token", None)
        ref = f"{rel}:{line.lineno}" if line is not None and getattr(line, "lineno", None) else rel
        context = ""
        if node.message_context is not None:
            context = node.message_context.var if isinstance(node.message_context.var, str) else \
                node.message_context.var.literal
        if isinstance(node, TranslateNode):
            var = node.filter_expression.var
            msgid = getattr(var, "literal", None)
            if isinstance(msgid, str):   # Django looks a literal up with % doubled (and undoes it after)
                _add(found, msgid.replace("%", "%%"), ref, context=context)
        else:
            singular, _ = node.render_token_list(node.singular)
            plural = node.render_token_list(node.plural)[0] if node.plural and node.countervar else ""
            _add(found, singular, ref, plural, context, python_format="%(" in singular)


_JS_STRING = r'"(?:[^"\\\n]|\\.)*"'
_JS_CALL = re.compile(r'(?<![\w.$])t\(\s*(' + _JS_STRING + r'(?:\s*\+\s*' + _JS_STRING + r')*)')


def js_files():
    return sorted((Path(settings.BASE_DIR) / "static" / "js").glob("*.js"))


def _js_messages(path, rel, found):
    """t("...") calls in a script (string literals joined with + are one message)."""
    text = path.read_text(encoding="utf-8")
    for m in _JS_CALL.finditer(text):
        msgid = "".join(json.loads(lit) for lit in re.findall(_JS_STRING, m.group(1)))
        _add(found, msgid, f"{rel}:{text.count(chr(10), 0, m.start()) + 1}")


def js_msgids():
    """Messages the scripts translate with t(): sent to the page in the site language (base.html)."""
    found = {}
    base = Path(settings.BASE_DIR)
    for path in js_files():
        _js_messages(path, path.relative_to(base).as_posix(), found)
    return sorted(f.msgid for f in found.values())


def source_files():
    """Templates and Python modules of the project (not migrations, tests or third-party code)."""
    base = Path(settings.BASE_DIR)
    skip = {".venv", "venv", "env", "node_modules", "staticfiles", "media", "tools", "locale"}
    templates, modules = [], []
    for path in sorted(base.rglob("*")):
        parts = path.relative_to(base).parts
        if any(p in skip or p.startswith(".") for p in parts[:-1]) or "migrations" in parts:
            continue
        if path.suffix == ".html" and "templates" in parts:
            templates.append(path)
        elif path.suffix == ".py" and path.name not in ("tests.py", "manage.py") and not path.name.startswith("test_"):
            modules.append(path)
    return templates, modules


def extract():
    """Every translatable message in the project: {(context, msgid): Found}."""
    base = Path(settings.BASE_DIR)
    found = {}
    templates, modules = source_files()
    for path in modules:
        _python_messages(path, path.relative_to(base).as_posix(), found)
    for path in templates:
        _template_messages(path, path.relative_to(base).as_posix(), found)
    for path in js_files():
        _js_messages(path, path.relative_to(base).as_posix(), found)
    return found


def merge(po_path, language, found):
    """Bring a .po file up to date with the messages found: keep translations, add new messages, mark the ones
    no longer used as obsolete. Returns (added, obsolete, untranslated)."""
    po_path = Path(po_path)
    if po_path.exists():
        header, old = read_po(po_path)
    else:
        header, old = None, []
    if header is None:
        header = Entry(msgid="", msgstr=(
            "Project-Id-Version: Python & Node Hub\n"
            f"Language: {language}\n"
            "MIME-Version: 1.0\n"
            "Content-Type: text/plain; charset=UTF-8\n"
            "Content-Transfer-Encoding: 8bit\n"
            + (f"Plural-Forms: {PLURAL_FORMS[language]}\n" if language in PLURAL_FORMS else "")))
    by_key = {e.key: e for e in old}
    entries, added = [], 0
    for key in sorted(found, key=lambda k: (found[k].refs[0], k)):
        f = found[key]
        e = by_key.pop(key, None)
        if e is None:
            added += 1
            e = Entry(msgid=f.msgid, context=f.context, plural=f.plural)
        e.obsolete = False
        e.refs = list(f.refs)
        e.plural = f.plural
        if f.plural:
            n = int(PLURAL_FORMS.get(language, "nplurals=2").split("nplurals=")[1].split(";")[0])
            e.plurals = (e.plurals + [""] * n)[:n] if e.plurals else [""] * n
        e.flags.discard("python-format")
        if f.python_format:
            e.flags.add("python-format")
        entries.append(e)
    obsolete = [e for e in by_key.values() if e.msgid]
    for e in obsolete:
        e.obsolete = True
        e.refs = []
    po_path.parent.mkdir(parents=True, exist_ok=True)
    write_po(po_path, header, entries + obsolete)
    return added, len(obsolete), sum(1 for e in entries if not e.translated)


def check(po_path, found):
    """(msgids used in the code but missing from the .po, msgids in the .po that are not translated)."""
    if not Path(po_path).exists():
        return [f.msgid for f in found.values()], []
    _, entries = read_po(po_path)
    by_key = {e.key: e for e in entries if not e.obsolete}
    missing = [f.msgid for k, f in found.items() if k not in by_key]
    untranslated = [by_key[k].msgid for k in found if k in by_key and not by_key[k].translated]
    return missing, untranslated

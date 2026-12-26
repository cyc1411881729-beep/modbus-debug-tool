"""YAML 解析/生成：优先 PyYAML，未装时用内置子集解析器。"""
import json
import re


def _yaml_strip_comment(s):
    quote = ""
    for i, c in enumerate(s):
        if quote:
            if c == quote and (i == 0 or s[i - 1] != "\\"):
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def _yaml_lines(text):
    out = []
    for idx, raw in enumerate(text.lstrip("\ufeff").splitlines()):
        expanded = raw.replace("\t", "  ")
        trimmed = expanded.strip()
        if not trimmed or trimmed.startswith("#") or trimmed in ("---", "..."):
            continue
        indent = len(expanded) - len(expanded.lstrip(" "))
        out.append((indent, _yaml_strip_comment(expanded[indent:]), idx + 1))
    return out


def _yaml_scalar(s):
    t = s.strip()
    if t in ("", "~") or t.lower() == "null":
        return None
    if t.lower() == "true":
        return True
    if t.lower() == "false":
        return False
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        try:
            return json.loads(t)
        except ValueError:
            return t[1:-1]
    if len(t) >= 2 and t[0] == "'" and t[-1] == "'":
        return t[1:-1].replace("''", "'")
    if re.fullmatch(r"[-+]?0x[0-9a-fA-F]+", t):
        return int(t, 16)
    if re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", t):
        return float(t) if ("." in t or "e" in t or "E" in t) else int(t)
    if t[:1] in ("&", "*"):
        raise ValueError("不支持 YAML 锚点/别名（& / *），请写成普通值，或 pip install pyyaml")
    return t


def _yaml_split_flow(s):
    parts, depth, quote, cur = [], 0, "", ""
    for i, c in enumerate(s):
        if quote:
            cur += c
            if c == quote and (i == 0 or s[i - 1] != "\\"):
                quote = ""
            continue
        if c in "\"'":
            quote = c
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        if c == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += c
    if cur.strip():
        parts.append(cur)
    return parts


def _yaml_split_key(s):
    quote, depth = "", 0
    for i, c in enumerate(s):
        if quote:
            if c == quote and (i == 0 or s[i - 1] != "\\"):
                quote = ""
            continue
        if c in "\"'":
            quote = c
        elif c in "{[":
            depth += 1
        elif c in "}]":
            depth -= 1
        elif c == ":" and depth == 0 and (i == len(s) - 1 or s[i + 1] == " "):
            raw_key = s[:i].strip()
            if not raw_key:
                return None
            key = str(_yaml_scalar(raw_key)) if raw_key[:1] in "\"'" else raw_key
            return key, s[i + 1:].strip()
    return None


def _yaml_flow(s):
    t = s.strip()
    if t.startswith("{") and t.endswith("}"):
        obj = {}
        inner = t[1:-1].strip()
        if not inner:
            return obj
        for part in _yaml_split_flow(inner):
            kv = _yaml_split_key(part)
            if not kv:
                raise ValueError("YAML 流式映射里有一项看不懂：%s" % part.strip())
            obj[kv[0]] = _yaml_flow(kv[1])
        return obj
    if t.startswith("[") and t.endswith("]"):
        inner = t[1:-1].strip()
        return [_yaml_flow(p) for p in _yaml_split_flow(inner)] if inner else []
    return _yaml_scalar(t)


class _YamlParser:
    def __init__(self, lines):
        self.lines = lines
        self.pos = 0

    def parse(self):
        if not self.lines:
            return None
        value = self._block(self.lines[0][0])
        if self.pos < len(self.lines):
            _indent, text, no = self.lines[self.pos]
            raise ValueError("YAML 第 %d 行缩进对不上：%s" % (no, text))
        return value

    def _peek(self):
        return self.lines[self.pos] if self.pos < len(self.lines) else None

    def _block(self, indent):
        first = self._peek()
        if not first or first[0] < indent:
            return None
        if first[1] == "-" or first[1].startswith("- "):
            return self._list(indent)
        if _yaml_split_key(first[1]):
            return self._map(indent)
        self.pos += 1
        return _yaml_flow(first[1])

    def _map(self, indent):
        obj = {}
        while True:
            line = self._peek()
            if not line or line[0] != indent:
                break
            kv = _yaml_split_key(line[1])
            if not kv:
                break
            self.pos += 1
            obj[kv[0]] = self._value(kv[1], indent)
        return obj

    def _list(self, indent):
        arr = []
        while True:
            line = self._peek()
            if not line or line[0] != indent:
                break
            if not (line[1] == "-" or line[1].startswith("- ")):
                break
            rest = "" if line[1] == "-" else line[1][2:].strip()
            self.pos += 1
            if not rest:
                nxt = self._peek()
                arr.append(self._block(nxt[0]) if nxt and nxt[0] > indent else None)
                continue
            kv = _yaml_split_key(rest)
            if kv:
                item_indent = indent + 2
                obj = {kv[0]: self._value(kv[1], item_indent)}
                nxt = self._peek()
                if nxt and nxt[0] >= item_indent and _yaml_split_key(nxt[1]):
                    obj.update(self._map(nxt[0]))
                arr.append(obj)
            else:
                arr.append(_yaml_flow(rest))
        return arr

    def _value(self, inline, indent):
        if inline in ("|", ">", "|-", ">-"):
            parts, block_indent = [], -1
            while True:
                nxt = self._peek()
                if not nxt or nxt[0] <= indent:
                    break
                if block_indent < 0:
                    block_indent = nxt[0]
                parts.append(" " * max(0, nxt[0] - block_indent) + nxt[1])
                self.pos += 1
            return " ".join(parts) if inline.startswith(">") else "\n".join(parts)
        if inline:
            return _yaml_flow(inline)
        nxt = self._peek()
        if not nxt:
            return None
        if nxt[0] > indent:
            return self._block(nxt[0])
        if nxt[0] == indent and (nxt[1] == "-" or nxt[1].startswith("- ")):
            return self._list(indent)
        return None


def yaml_load(text):
    """Parse YAML (or JSON) text. Raises ValueError with a readable message."""
    trimmed = text.strip()
    if not trimmed:
        raise ValueError("YAML 内容是空的")
    if trimmed.startswith("{"):
        try:
            return json.loads(trimmed)
        except ValueError:
            pass
    try:
        import yaml  # PyYAML, optional
    except ImportError:
        return _YamlParser(_yaml_lines(text)).parse()
    try:
        return yaml.safe_load(text)
    except Exception as e:
        raise ValueError("YAML 解析失败：%s" % e)


def _yaml_needs_quote(s):
    if s == "":
        return True
    if s.lower() in ("true", "false", "null", "~", "yes", "no", "on", "off"):
        return True
    if re.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", s):
        return True
    if s != s.strip() or re.search(r"[:#{}[\],&*!|>'\"%@]", s):
        return True
    return s[:1] in "-?:"


def _yaml_scalar_text(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v) if isinstance(v, float) and not v.is_integer() else str(int(v)) if isinstance(v, float) else str(v)
    s = str(v)
    return json.dumps(s, ensure_ascii=False) if _yaml_needs_quote(s) else s


def _yaml_is_scalar(v):
    return v is None or isinstance(v, (str, int, float, bool))


def _yaml_flow_text(v):
    if isinstance(v, list):
        return "[" + ", ".join(_yaml_flow_text(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join("%s: %s" % (k, _yaml_flow_text(val)) for k, val in v.items()) + "}"
    return _yaml_scalar_text(v)


def _yaml_flowable(v):
    if isinstance(v, list):
        return bool(v) and all(_yaml_is_scalar(x) for x in v)
    if isinstance(v, dict):
        return 0 < len(v) <= 8 and all(_yaml_is_scalar(val) for val in v.values())
    return False


def _yaml_emit(v, indent, lines):
    pad = " " * indent
    if isinstance(v, list):
        if not v:
            lines.append(pad + "[]")
            return
        for item in v:
            if _yaml_is_scalar(item) or _yaml_flowable(item):
                lines.append("%s- %s" % (pad, _yaml_flow_text(item)))
            elif isinstance(item, dict):
                sub = []
                _yaml_emit(item, indent + 2, sub)
                lines.append("%s- %s" % (pad, sub[0][indent + 2:]))
                lines.extend(sub[1:])
            else:
                lines.append("%s- %s" % (pad, _yaml_flow_text(item)))
        return
    if isinstance(v, dict):
        if not v:
            lines.append(pad + "{}")
            return
        for key, val in v.items():
            if _yaml_is_scalar(val) or _yaml_flowable(val) or (isinstance(val, list) and not val):
                lines.append("%s%s: %s" % (pad, key, _yaml_flow_text(val)))
            else:
                lines.append("%s%s:" % (pad, key))
                _yaml_emit(val, indent + 2, lines)
        return
    lines.append(pad + _yaml_scalar_text(v))


def yaml_dump(value):
    lines = []
    _yaml_emit(value, 0, lines)
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------- config model

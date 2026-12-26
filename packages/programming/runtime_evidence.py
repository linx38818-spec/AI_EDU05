"""Bounded Python diagnostic clues. Sandbox output is untrusted text."""
import re


RUNTIME_KINDS = frozenset({
    "IndexError", "KeyError", "TypeError", "ZeroDivisionError", "ValueError",
    "NameError", "UnboundLocalError", "RecursionError",
})
DETAILS = frozenset({
    "index_out_of_range", "invalid_subscript_index", "missing_key", "not_iterable",
    "invalid_operand_types", "division_by_zero", "invalid_integer", "decimal_token",
    "unknown_name", "recursion_depth", "unspecified",
})
SAFE_TYPES = frozenset({"int", "float", "str", "list", "tuple", "dict", "NoneType", "bool", "set"})
FRAME = re.compile(r'^  File "submission[.]py", line ([1-9][0-9]{0,2}), in [^\n]{1,96}$')
TRACEBACK = "Traceback (most recent call last):"


def _detail(kind, message):
    if kind == "IndexError":
        return "index_out_of_range"
    if kind == "KeyError":
        return "missing_key"
    if kind == "TypeError":
        if "not iterable" in message or "object is not an iterator" in message:
            return "not_iterable"
        if "indices must be integers" in message or "indices must be integer" in message:
            return "invalid_subscript_index"
        return "invalid_operand_types"
    if kind == "ZeroDivisionError":
        return "division_by_zero"
    if kind == "ValueError" and message.startswith("invalid literal for int()"):
        # Disclose the lexical class only. The failing literal itself may be private.
        if re.search(r": ['\"][+-]?[0-9]{0,24}[.][0-9]{1,24}['\"]$", message):
            return "decimal_token"
        return "invalid_integer"
    if kind in {"NameError", "UnboundLocalError"}:
        return "unknown_name"
    if kind == "RecursionError":
        return "recursion_depth"
    return "unspecified"


def bounded_trace(value, max_line=400):
    """Revalidate tool-provided data at the model boundary."""
    if not isinstance(value, dict) or set(value) != {"kind", "hint", "stack", "types"}:
        return None
    kind, hint, stack, types = (value[k] for k in ("kind", "hint", "stack", "types"))
    if not isinstance(kind, str) or kind not in RUNTIME_KINDS or not isinstance(hint, str) or hint not in DETAILS:
        return None
    if not isinstance(stack, list) or not 1 <= len(stack) <= 6 or any(
            type(line) is not int or not 1 <= line <= min(max_line, 400) for line in stack):
        return None
    if not isinstance(types, list) or len(types) > 3 or any(
            not isinstance(t, str) or t not in SAFE_TYPES for t in types):
        return None
    return {"kind":kind, "hint":hint, "stack":stack[:], "types":types[:]}


def runtime_trace(stderr, source):
    """Use only the final trace, with no path, messages, locals, values or test I/O."""
    if not isinstance(stderr, str) or len(stderr) > 16_384:
        return None
    _, marker, suffix = stderr.rpartition(TRACEBACK+"\n")
    if not marker:
        return None
    lines = suffix.rstrip().splitlines()
    if not lines:
        return None
    kind, _, message = lines[-1].partition(":")
    if kind not in RUNTIME_KINDS or len(message) > 512:
        return None
    stack = [int(m.group(1)) for line in lines[:-1] if (m:=FRAME.fullmatch(line))]
    if len(stack) > 6:
        stack = stack[:1]+stack[-5:]
    types = [] if kind != "TypeError" else list(dict.fromkeys(
        part for part in re.findall(r"'([A-Za-z]{1,12})'", message) if part in SAFE_TYPES))[:3]
    if kind=="TypeError" and message.strip()=='can only concatenate str (not "int") to str':
        types=["str","int"]
    return bounded_trace({"kind":kind, "hint":_detail(kind,message.strip()),
                          "stack":stack, "types":types},len(source.splitlines()))

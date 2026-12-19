"""小型 AST 验证探针。只生成隔离副本，候选无法提供任意补丁。"""

import ast
from copy import deepcopy


PROBES = {
    "syntax": "syntax", "range_stop": "boundary", "mutable_default": "function_parameter",
    "add_to_mul": "logic", "sub_to_add": "logic", "floor_division": "logic",
    "inclusive_threshold": "boundary", "dict_default": "data_structure",
    "reverse_slice": "data_structure", "even_parity": "logic", "lowercase": "logic",
}
CANDIDATE = {
    "type": "object", "additionalProperties": False, "required": ["line", "probe"],
    "properties": {"line": {"type": "integer", "minimum": 1, "maximum": 400},
                   "probe": {"enum": list(PROBES)}},
}
NULLABLE = {"anyOf": [CANDIDATE, {"type": "null"}]}


def prediction(candidate):
    return {"line": candidate["line"], "error_type": PROBES[candidate["probe"]]}


def _replace(node, probe):
    if probe == "range_stop" and isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "range" and len(node.args) == 2 and not node.keywords:
            node.args[1] = ast.BinOp(node.args[1], ast.Add(), ast.Constant(1))
            return True
    replacements = {"add_to_mul": (ast.Add, ast.Mult), "sub_to_add": (ast.Sub, ast.Add),
                    "floor_division": (ast.Div, ast.FloorDiv)}
    if probe in replacements and isinstance(node, ast.BinOp):
        before, after = replacements[probe]
        if isinstance(node.op, before):
            node.op = after()
            return True
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        if probe == "inclusive_threshold" and isinstance(node.ops[0], ast.Gt):
            node.ops[0] = ast.GtE()
            return True
        if (probe == "even_parity" and isinstance(node.left, ast.BinOp)
                and isinstance(node.left.op, ast.Mod) and isinstance(node.left.right, ast.Constant)
                and node.left.right.value == 2 and isinstance(node.ops[0], ast.Eq)
                and isinstance(node.comparators[0], ast.Constant) and node.comparators[0].value == 1):
            node.comparators[0] = ast.Constant(0)
            return True
    if probe == "reverse_slice" and isinstance(node, ast.Slice):
        if node.lower is node.upper is None and isinstance(node.step, ast.Constant) and node.step.value == 1:
            node.step = ast.UnaryOp(ast.USub(), ast.Constant(1))
            return True
    if probe == "lowercase" and isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
        if isinstance(node.value.func, ast.Name) and node.value.func.id == "input":
            node.value = ast.Call(ast.Attribute(node.value, "lower", ast.Load()), [], [])
            return True
    if probe == "mutable_default" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        defaults = node.args.defaults
        matches = [i for i, value in enumerate(defaults)
                   if (isinstance(value, ast.List) and not value.elts)
                   or (isinstance(value, ast.Dict) and not value.keys)]
        if len(matches) == 1:
            i = matches[0]
            arg = (node.args.posonlyargs + node.args.args)[i - len(defaults)].arg
            value = defaults[i]
            defaults[i] = ast.Constant(None)
            init = ast.If(ast.Compare(ast.Name(arg, ast.Load()), [ast.Is()], [ast.Constant(None)]),
                          [ast.Assign([ast.Name(arg, ast.Store())], value)], [])
            node.body.insert(int(ast.get_docstring(node) is not None), init)
            return True
    return False


class _DictDefault(ast.NodeTransformer):
    def __init__(self, target):
        self.target = target

    def visit_Subscript(self, node):
        if node is self.target:
            return ast.Call(ast.Attribute(node.value, "get", ast.Load()), [node.slice, ast.Constant(0)], [])
        return self.generic_visit(node)


def isolated_variant(source, candidate):
    probe, line = candidate["probe"], candidate["line"]
    try:
        tree = ast.parse(source)
        def on_line(node):
            if getattr(node, "lineno", None) == line:
                return True
            return (probe == "mutable_default" and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and any(default.lineno == line for default in node.args.defaults))

        nodes = [node for node in ast.walk(tree) if on_line(node)]
        if probe == "dict_default":
            matches = [node for node in nodes if isinstance(node, ast.Subscript)
                       and isinstance(node.ctx, ast.Load) and isinstance(node.slice, ast.Name)]
            if len(matches) != 1:
                return None
            return ast.unparse(ast.fix_missing_locations(_DictDefault(matches[0]).visit(tree)))
        matches = [node for node in nodes if _replace(deepcopy(node), probe)]
        if len(matches) != 1:
            return None
        _replace(matches[0], probe)
        return ast.unparse(ast.fix_missing_locations(tree))
    except (SyntaxError, ValueError, RecursionError, TypeError):
        return None


def adjacent_dict_load(source, line):
    """仅在模型指到了写索引时，寻找同一作用域、同一字典的唯一相邻读索引。"""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, TypeError, RecursionError):
        return None
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    def scope(node):
        while not isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            node = parents[node]
        return node

    subscripts = [node for node in ast.walk(tree) if isinstance(node, ast.Subscript)
                  and isinstance(node.value, ast.Name) and isinstance(node.slice, ast.Name)]
    writes = [node for node in subscripts if node.lineno == line and isinstance(node.ctx, ast.Store)]
    if len(writes) != 1 or any(node.lineno == line and isinstance(node.ctx, ast.Load) for node in subscripts):
        return None
    write = writes[0]
    reads = [node for node in subscripts if abs(node.lineno - line) == 1 and isinstance(node.ctx, ast.Load)
             and node.value.id == write.value.id and scope(node) is scope(write)]
    return reads[0].lineno if len(reads) == 1 else None

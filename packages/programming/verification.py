"""R02. Plan single-site interventions on source text. Never execute the submission here."""
import ast
from copy import deepcopy
from dataclasses import dataclass
from .hypothesis import PROBES, _replace as apply_legacy_probe, adjacent_dict_load, isolated_variant

# Names describe direction. Families are hypotheses, not scoring labels.
BINARY = {"add": ast.Add, "sub": ast.Sub, "mul": ast.Mult, "div": ast.Div,
          "floor": ast.FloorDiv, "mod": ast.Mod}
COMPARE = {"lt": ast.Lt, "le": ast.LtE, "gt": ast.Gt, "ge": ast.GtE,
           "eq": ast.Eq, "ne": ast.NotEq, "in": ast.In, "notin": ast.NotIn}
NAMES = {"add_mul": "add_to_mul", "sub_add": "sub_to_add", "div_floor": "floor_division",
         "gt_ge": "inclusive_threshold"}
SWAPS = {"lt": ("le","gt","ge"), "gt": ("ge","lt","le"), "le": ("lt","ge","gt"),
         "ge": ("gt","le","lt"), "eq": ("ne",), "ne": ("eq",), "in": ("notin",), "notin": ("in",)}
LEGACY_NODE_PROBES = {
    ast.Assign: "lowercase",
    ast.Compare: "even_parity",
    ast.FunctionDef: "mutable_default",
    ast.AsyncFunctionDef: "mutable_default",
    ast.Slice: "reverse_slice",
}
INDEXED_LEGACY_PROBES = frozenset(LEGACY_NODE_PROBES.values())
TOPICS = {"FunctionDef":"functional", "AsyncFunctionDef":"functional", "Slice":"sequences",
          "Assign":"strings", "BinOp":"arithmetic", "AugAssign":"arithmetic", "Compare":"comparison",
          "BoolOp":"boolean", "Subscript":"sequences", "Call":"types"}
KINDS = {**PROBES, "range_less":"boundary", "index_prev":"boundary","index_next":"boundary",
         "stop_more":"boundary","stop_less":"boundary","start_more":"boundary","start_less":"boundary",
         "toggle_and_or":"logic","to_int":"runtime","to_str":"runtime","int_input":"runtime",
         "float_input":"runtime","min_max":"logic","max_min":"logic","read_default":"runtime",
         "length_index":"runtime","distinct_items":"logic","reverse_order":"logic",
         "sort_ascending":"logic","sort_descending":"logic","drop_not":"logic"}
for old in BINARY:
    for new in BINARY:
        if new != old:
            KINDS[NAMES.get(old+"_"+new,old+"_"+new)] = "logic"
for old, others in SWAPS.items():
    for new in others:
        KINDS[NAMES.get(old+"_"+new,old+"_"+new)] = (
            "boundary" if old[0] == new[0] and old[0] in "lg" else "logic")
CANDIDATE = {"type":"object","additionalProperties":False,"required":["line","probe"],
             "properties":{"line":{"type":"integer","minimum":1,"maximum":400},
                           "probe":{"enum":sorted(KINDS)}, "site":{"type":"integer","minimum":1,"maximum":64}}}
NULLABLE = {"anyOf":[CANDIDATE,{"type":"null"}]}


def _builtin(node):
    return node.func.id if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) else ""


def _options(n):
    if isinstance(n,(ast.BinOp,ast.AugAssign)):
        for old, op in BINARY.items():
            if isinstance(n.op,op):
                return [(NAMES.get(old+"_"+k,old+"_"+k), k) for k in BINARY if k!=old]
    if isinstance(n,ast.Compare) and len(n.ops)==1:
        for old, op in COMPARE.items():
            if isinstance(n.ops[0],op):
                return [(NAMES.get(old+"_"+k,old+"_"+k), k) for k in SWAPS[old]]
    if isinstance(n,ast.BoolOp):
        return [("toggle_and_or",None)]
    if isinstance(n,ast.UnaryOp) and isinstance(n.op,ast.Not):
        return [("drop_not",None)]
    if isinstance(n,ast.Subscript) and isinstance(n.ctx,ast.Load):
        if isinstance(n.slice,ast.Slice):
            keys = []
            if n.slice.upper: keys += ["stop_more","stop_less"]
            if n.slice.lower: keys += ["start_more","start_less"]
            if not n.slice.step: keys += ["reverse_order"]
        else:
            keys = ["index_prev","index_next","read_default"]
            if _builtin(n.slice)=="len" and len(n.slice.args)==1 and ast.dump(n.value)==ast.dump(n.slice.args[0]):
                keys = ["length_index"]
        return [(k,None) for k in keys]
    if isinstance(n,ast.Call) and not any(isinstance(a,ast.Starred) for a in n.args):
        name = _builtin(n)
        if name=="range" and not n.keywords and 1<=len(n.args)<=3:
            return [("range_stop",None),("range_less",None)]
        if name=="input" and not n.args and not n.keywords:
            return [("int_input",None),("float_input",None)]
        if name in ("min","max") and n.args:
            return [(name+"_"+("min" if name=="max" else "max"),None)]
        if len(n.args)==1 and not n.keywords:
            if name in ("int","str"):
                return [("to_str" if name=="int" else "to_int",None)]
            if name=="sorted":
                return [("sort_descending",None)]
            if name in ("sum","len"):
                return [("distinct_items",None)]
        if name=="sorted" and len(n.keywords)==1 and n.keywords[0].arg=="reverse":
            arg=n.keywords[0].value
            if isinstance(arg,ast.Constant) and arg.value is True:
                return [("sort_ascending",None)]
    return []


def _offset(expr, more):
    return ast.BinOp(expr,ast.Add() if more else ast.Sub(),ast.Constant(1))


def _transform(n,key,op):
    if key in INDEXED_LEGACY_PROBES:
        if not apply_legacy_probe(n, key):
            raise ValueError("legacy_probe_incompatible")
        return n
    if isinstance(n,(ast.BinOp,ast.AugAssign)):
        n.op=BINARY[op]()
    elif isinstance(n,ast.Compare):
        n.ops[0]=COMPARE[op]()
    elif key=="toggle_and_or":
        n.op=ast.Or() if isinstance(n.op,ast.And) else ast.And()
    elif key=="drop_not":
        return n.operand
    elif key in ("index_next","index_prev","length_index"):
        n.slice=_offset(n.slice,key=="index_next")
    elif key in ("read_default", "dict_default"):
        return ast.Call(ast.Attribute(n.value,"get",ast.Load()),[n.slice,ast.Constant(0)],[])
    elif key=="reverse_order":
        n.slice.step=ast.UnaryOp(ast.USub(),ast.Constant(1))
    elif key.startswith(("start_","stop_")):
        attr="lower" if key.startswith("start") else "upper"
        setattr(n.slice,attr,_offset(getattr(n.slice,attr),key.endswith("more")))
    elif key.startswith("range_"):
        i=int(len(n.args)>1)
        n.args[i]=_offset(n.args[i],key=="range_stop")
    elif key in ("float_input","int_input"):
        return ast.Call(ast.Name(key.split("_")[0],ast.Load()),[n],[])
    elif key=="distinct_items":
        n.args[0]=ast.Call(ast.Name("set",ast.Load()),[n.args[0]],[])
    elif key.startswith("sort_"):
        n.keywords=[ast.keyword("reverse",ast.Constant(key=="sort_descending"))]
    else:
        n.func.id=key.split("_")[-1]
    return n


def _sites(tree):
    nodes=sorted((n for n in ast.walk(tree) if hasattr(n,"lineno")),
                 key=lambda n:(n.lineno,n.col_offset,n.end_lineno,n.end_col_offset,type(n).__name__))
    sites=[]
    for n in nodes:
        options=dict(_options(n))
        # Publish the same node eligibility used for execution, including older probes.
        legacy_probe=LEGACY_NODE_PROBES.get(type(n))
        if legacy_probe and apply_legacy_probe(deepcopy(n), legacy_probe):
            options[legacy_probe]=None
        if isinstance(n,ast.Subscript) and isinstance(n.ctx,ast.Load) and isinstance(n.slice,ast.Name):
            options["dict_default"]=None
        if not options:
            continue
        if len(sites)>=64:
            # Never infer uniqueness from a truncated index.
            return []
        name=_builtin(n)
        topic={"range":"iteration","input":"types","min":"aggregation","max":"aggregation",
               "sorted":"ordering","sum":"aggregation","len":"aggregation"}.get(name,TOPICS.get(type(n).__name__,"boolean"))
        signal=None
        if "length_index" in options:
            signal="index_at_length"
        elif isinstance(n,ast.BinOp) and isinstance(n.op,(ast.Div,ast.FloorDiv,ast.Mod)) and isinstance(n.right,ast.Constant) and n.right.value==0:
            signal="constant_zero_divisor"
        elif isinstance(n,ast.Compare) and ast.dump(n.left)==ast.dump(n.comparators[0]):
            signal="same_operands"
        sites.append((n,{"signal":signal,"site":len(sites)+1,"line":n.lineno,"column_utf8":n.col_offset,
                         "node":type(n).__name__,"topic":topic,"options":sorted(options)},options))
    return sites


def sites(source):
    if not isinstance(source,str) or len(source)>16384 or len(source.splitlines())>400:
        return []
    try:
        return [info for _,info,_ in _sites(ast.parse(source))]
    except (SyntaxError,RecursionError,ValueError,TypeError):
        return []


@dataclass(frozen=True)
class Variant:
    source: str | None
    line: int
    reason: str
    site: int | None = None


def prepare(source,candidate):
    """A site disambiguates a line. A unique adjacent site can repair a one-line offset."""
    if not isinstance(candidate,dict) or set(candidate)-{"line","probe","site"}:
        return Variant(None,0,"invalid_candidate")
    key,line,site=candidate.get("probe"),candidate.get("line"),candidate.get("site")
    if (not isinstance(key,str) or key not in KINDS or type(line)!=int or not 1<=line<=400
            or ("site" in candidate and (type(site)!=int or not 1<=site<=64))
            or not isinstance(source,str) or len(source)>16384 or len(source.splitlines())>400):
        return Variant(None,0,"invalid_candidate")
    try:
        tree=ast.parse(source)
        choices=[item for item in _sites(tree) if key in item[2]]
        matches=[item for item in choices if item[1]["line"]==line]
        if site is not None:
            matches=[item for item in choices if item[1]["site"]==site and abs(item[1]["line"]-line)<=1]
        if len(matches)>1:
            return Variant(None,line,"ambiguous_site")
        if matches:
            target,info,options=matches[0]

            class Edit(ast.NodeTransformer):
                def visit(self,node):
                    if node is target:
                        return _transform(node,key,options[key])
                    return super().visit(node)

            updated=ast.unparse(ast.fix_missing_locations(Edit().visit(tree)))
            ast.parse(updated)
            if len(updated)>16384:
                return Variant(None,line,"oversize_variant")
            return Variant(updated,info["line"],"selected",info["site"])
        if key in PROBES and site is None and key not in ("range_stop","add_to_mul","floor_division","sub_to_add","inclusive_threshold"):
            variant=isolated_variant(source,candidate)
            if not variant and key=="dict_default":
                line=adjacent_dict_load(source,line) or line
                variant=isolated_variant(source,dict(candidate,line=line))
            if variant and len(variant)<=16384:
                return Variant(variant,line,"legacy_unique")
        return Variant(None,line,"incompatible_site")
    except (SyntaxError,RecursionError,ValueError,TypeError,OverflowError):
        return Variant(None,line,"unparseable")


VALID={"passed","assertion_failed","runtime_error","syntax_error"}


def case_map(rows,ids):
    if not ids or len(set(ids))!=len(ids) or len(rows)!=len(ids):
        return {}
    values={r["id"]:r["status"] for r in rows}
    return values if values.keys()==set(ids) and set(values.values())<=VALID else {}


def compare(before,after,distinct_inputs):
    if not before or not after or before.keys()!=after.keys() or not set(after.values())<=VALID or not set(before.values())<=VALID:
        return "uncertain","incomplete_retest",[],[]
    fixed=sorted(k for k in before if before[k]!="passed" and after[k]=="passed")
    lost=sorted(k for k in before if before[k]=="passed" and after[k]!="passed")
    if lost:
        return "refuted","regression",fixed,lost
    if not fixed:
        return "uncertain","no_observed_repair",[],[]
    if not all(s=="passed" for s in after.values()):
        return "uncertain","partial_repair",fixed,[]
    if distinct_inputs<2:
        return "uncertain","weak_suite",fixed,[]
    return "supported","all_observed_failures_repaired",fixed,[]


def syntax_line(findings,before):
    lines={r["line"] for r in findings if r.get("code")=="E000" and type(r.get("line")) is int}
    return next(iter(lines)) if len(lines)==1 and set(before.values())=={"syntax_error"} else None

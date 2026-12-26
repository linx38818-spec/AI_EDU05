"""Suggest single-node corrections that are linked to a structured failure."""
import ast
import builtins
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass

from .runtime_evidence import bounded_trace
from .verification import Variant, prepare as prepare_existing, sites as existing_sites


RECIPES = {
    "iterable_text": "将迭代源转为文本，保留每个元素的处理",
    "decimal_parse": "解析小数输入，保留后续运算",
    "visible_name": "尝试引用当前作用域唯一的相近变量名",
    "recursive_progress": "让递归实参按已有终止条件方向推进",
    "normalize_key": "统一字典查询键和现有小写键的大小写",
}
SHARED_RECIPES = {"length_index","index_prev","index_next","int_input","sub_to_add","dict_default"}


def call_name(node):
    return node.func.id if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) else None


def one_edit(a,b):
    if a==b or abs(len(a)-len(b))>1:
        return False
    if len(a)==len(b):
        return sum(x!=y for x,y in zip(a,b))==1
    short,long=sorted((a,b),key=len)
    return any(long[:i]+long[i+1:]==short for i in range(len(long)))


@dataclass
class Alternative:
    probe: str
    node: ast.AST
    evidence: str
    trigger: int
    argument: object = None
    shared: dict | None = None
    rank: int = 0


class Source:
    def __init__(self, source):
        self.text=source
        self.tree=ast.parse(source)
        self.nodes=list(ast.walk(self.tree))
        self.parent={child:node for node in self.nodes for child in ast.iter_child_nodes(node)}
        self.ast_sites=existing_sites(source)
        self.funcs=(ast.FunctionDef,ast.AsyncFunctionDef)

    def owner(self,node):
        while node in self.parent:
            node=self.parent[node]
            if isinstance(node,(*self.funcs,ast.ClassDef,ast.Lambda)):
                return node
        return self.tree

    def defs(self,node):
        owner=self.owner(node)
        # Resolve a unique definition. Do not guess through rebinding, branches or shadowed parameters.
        stores=[n for n in self.nodes if isinstance(n,ast.Name) and n.id==node.id
                and isinstance(n.ctx,ast.Store) and self.owner(n) is owner]
        if len(stores)==1:
            assignment=self.parent[stores[0]]
            if (isinstance(assignment,ast.Assign) and len(assignment.targets)==1
                    and isinstance(owner.body,list) and assignment in owner.body and assignment.lineno<node.lineno):
                return assignment.value
        return None

    def argument_at_call(self,node,caller):
        owner=self.owner(node)
        if not caller or not isinstance(owner,ast.FunctionDef) or owner not in self.tree.body:
            return None
        parameters=owner.args.args
        params=[arg.arg for arg in parameters]
        if params.count(node.id)!=1 or owner.args.posonlyargs or owner.args.vararg:
            return None
        invocations=[n for n in self.nodes if getattr(n,"lineno",None)==caller
                     and call_name(n)==owner.name and len(n.args)==len(params) and not n.keywords]
        return invocations[0].args[params.index(node.id)] if len(invocations)==1 else None

    def origins(self,node,depth=3,caller=None):
        yield node
        if not depth:
            return
        if isinstance(node,ast.Name):
            definition=self.defs(node)
            if definition is None:
                definition=self.argument_at_call(node,caller)
            if definition is not None:
                yield from self.origins(definition,depth-1,caller)
        elif isinstance(node,(ast.BinOp,ast.UnaryOp)):
            for child in ast.iter_child_nodes(node):
                if isinstance(child,ast.expr):
                    yield from self.origins(child,depth-1,caller)

    def shared(self,n,probe,evidence,line,rank=0):
        for s in self.ast_sites:
            if s["line"]==n.lineno and s["column_utf8"]==n.col_offset and s["node"]==type(n).__name__ and probe in s["options"]:
                return Alternative(probe,n,evidence,line,shared=dict(line=s["line"],probe=probe,site=s["site"]),rank=rank)
        return None

    def runtime_candidates(self, trace):
        line=trace["stack"][-1]
        caller=trace["stack"][-2] if len(trace["stack"])>=2 else None
        nodes=[n for n in self.nodes if getattr(n,"lineno",None)==line]
        if trace["kind"]=="IndexError":
            for n in nodes:
                if isinstance(n,ast.Subscript) and isinstance(n.ctx,ast.Load):
                    exact=self.shared(n,"length_index","index_equal_to_length",line)
                    if exact:
                        yield exact
                    else:
                        for i,key in enumerate(("index_prev","index_next")):
                            yield self.shared(n,key,"subscript_offset",line,rank=3+i)
        elif trace["kind"]=="KeyError":
            for n in nodes:
                if isinstance(n,ast.Subscript) and isinstance(n.ctx,ast.Load):
                    mapping=self.defs(n.value) if isinstance(n.value,ast.Name) else n.value
                    if (isinstance(mapping,ast.Dict) and mapping.keys and all(isinstance(k,ast.Constant)
                            and type(k.value) is str and k.value==k.value.lower() for k in mapping.keys)):
                        yield Alternative("normalize_key",n,"lowercase_mapping_keys",line)
                    yield self.shared(n,"dict_default","mapping_lookup",line,rank=5)
        elif trace["kind"]=="TypeError":
            if trace["hint"]=="not_iterable" and "int" in trace["types"]:
                for n in nodes:
                    if isinstance(n,(ast.For,ast.comprehension)):
                        yield Alternative("iterable_text",n.iter,"integer_iteration",line)
                    elif isinstance(n,(ast.ListComp,ast.SetComp,ast.DictComp,ast.GeneratorExp)):
                        for generator in n.generators:
                            if generator.iter.lineno==line:
                                yield Alternative("iterable_text",generator.iter,"integer_iteration",line)
            elif trace["hint"]=="invalid_subscript_index":
                for n in nodes:
                    if isinstance(n,ast.Subscript):
                        for origin in self.origins(n.slice):
                            if call_name(origin)=="input":
                                yield self.shared(origin,"int_input","index_input_definition",line)
            elif "str" in trace["types"] and ("int" in trace["types"] or "float" in trace["types"]):
                for n in nodes:
                    if isinstance(n,(ast.BinOp,ast.AugAssign)):
                        operands=(n.left,n.right) if isinstance(n,ast.BinOp) else (n.target,n.value)
                        for operand in operands:
                            for origin in self.origins(operand,caller=caller):
                                if call_name(origin)=="input":
                                    yield self.shared(origin,"int_input","numeric_input_definition",line)
        elif trace["kind"]=="ValueError" and trace["hint"]=="decimal_token":
            for n in nodes:
                if call_name(n)=="int" and len(n.args)==1 and not n.keywords:
                    yield Alternative("decimal_parse",n,"decimal_token_integer_parser",line)
        elif trace["kind"]=="ZeroDivisionError":
            for n in nodes:
                if isinstance(n,ast.BinOp) and isinstance(n.op,(ast.Div,ast.FloorDiv,ast.Mod)):
                    for origin in self.origins(n.right,caller=caller):
                        if isinstance(origin,ast.BinOp) and isinstance(origin.op,ast.Sub):
                            yield self.shared(origin,"sub_to_add","zero_denominator_definition",line)
        elif trace["kind"]=="NameError":
            for n in nodes:
                if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Load):
                    owner=self.owner(n)
                    names={x.id for x in self.nodes if isinstance(x,ast.Name) and isinstance(x.ctx,ast.Store)
                           and self.owner(x) is owner and x.lineno<n.lineno}
                    if n.id in names or n.id in vars(builtins) or n.id.startswith("_"):
                        continue
                    if isinstance(self.parent.get(n),ast.Call) and self.parent[n].func is n:
                        continue
                    edits={name for name in names if not name.startswith("_") and one_edit(name,n.id)}
                    if len(edits)==1:
                        yield Alternative("visible_name",n,"unique_near_local_binding",line,edits.pop())
        elif trace["kind"]=="RecursionError":
            for n in self.nodes:
                if getattr(n,"lineno",None) not in trace["stack"]:
                    continue
                owner=self.owner(n)
                if not isinstance(owner,ast.FunctionDef) or call_name(n)!=owner.name or len(n.args)!=1:
                    continue
                if len(owner.args.args)!=1 or n.keywords or not owner.body:
                    continue
                param=owner.args.args[0].arg
                guard=owner.body[0]
                if not isinstance(guard,ast.If) or not any(isinstance(x,ast.Return) for x in guard.body):
                    continue
                test=guard.test
                if not (isinstance(test,ast.Compare) and isinstance(test.left,ast.Name) and test.left.id==param
                        and len(test.ops)==1 and isinstance(test.ops[0],(ast.Lt,ast.LtE,ast.Eq))
                        and isinstance(test.comparators[0],ast.Constant) and type(test.comparators[0].value) is int):
                    continue
                arg=n.args[0]
                if isinstance(arg,ast.Name) and arg.id==param:
                    yield Alternative("recursive_progress",arg,"recursion_without_progress",line,1)
                elif (isinstance(arg,ast.BinOp) and isinstance(arg.op,ast.Add) and isinstance(arg.left,ast.Name)
                      and arg.left.id==param and isinstance(arg.right,ast.Constant)
                      and type(arg.right.value) is int and 1<=arg.right.value<=16):
                    yield Alternative("recursive_progress",arg,"recursion_away_from_guard",line,arg.right.value)


def runtime_options(source,cases):
    """Rank structural evidence, independent of task ID or grading labels."""
    traces=Counter()
    lines=len(source.splitlines())
    if len(source)>16_384 or lines>400:
        return []
    for c in cases:
        trace=bounded_trace(c.get("runtime_trace"),lines) if c.get("status")=="runtime_error" else None
        if trace:
            traces[(trace["kind"],trace["hint"],tuple(trace["stack"]),tuple(trace["types"]))]+=1
    if not traces:
        return []
    try:
        parsed=Source(source)
        if len(parsed.nodes)>2500:
            return []
        options={}
        ordered=sorted(traces,key=lambda t:(-traces[t],t))
        for kind,hint,stack,types in ordered[:3]:
            trace=dict(kind=kind,hint=hint,stack=list(stack),types=list(types))
            for option in parsed.runtime_candidates(trace):
                if option is not None:
                    key=(option.probe,option.node.lineno,option.node.col_offset)
                    options.setdefault(key,option)
        ranked=sorted(options.values(),key=lambda a:(a.rank,a.node.lineno,a.node.col_offset,a.probe))[:8]
        return [(dict(probe=a.probe,line=a.node.lineno,site=i,trigger_line=a.trigger,evidence=a.evidence),
                 parsed,a) for i,a in enumerate(ranked,1)]
    except (ValueError,SyntaxError,RecursionError,AttributeError):
        return []


def runtime_variant(source,item):
    public, parsed, option=item
    if option.shared is not None:
        return prepare_existing(source,option.shared)
    copied_nodes={}
    tree=deepcopy(parsed.tree,copied_nodes)
    node=copied_nodes[id(option.node)]

    class Intervention(ast.NodeTransformer):
        def visit(self,current):
            if current is not node:
                return super().visit(current)
            if option.probe=="visible_name":
                return ast.Name(id=option.argument,ctx=ast.Load())
            if option.probe=="decimal_parse":
                return ast.Call(func=ast.Name(id="float",ctx=ast.Load()),args=current.args,keywords=[])
            if option.probe=="iterable_text":
                return ast.Call(func=ast.Name(id="str",ctx=ast.Load()),args=[current],keywords=[])
            if option.probe=="recursive_progress":
                left=current.left if isinstance(current,ast.BinOp) else current
                return ast.BinOp(left=left,op=ast.Sub(),right=ast.Constant(option.argument))
            if option.probe=="normalize_key":
                current.slice=ast.Call(func=ast.Attribute(value=current.slice,attr="lower",ctx=ast.Load()),
                                       args=[],keywords=[])
                return current
            raise ValueError("unknown runtime probe")

    try:
        updated=ast.unparse(ast.fix_missing_locations(Intervention().visit(tree)))
        ast.parse(updated)
        if len(updated)<=16_384 and updated!=source:
            return Variant(updated,public["line"],"runtime_evidence_linked",public["site"])
    except (SyntaxError,RecursionError,ValueError,TypeError):
        pass
    return Variant(None,public["line"],"runtime_variant_invalid")

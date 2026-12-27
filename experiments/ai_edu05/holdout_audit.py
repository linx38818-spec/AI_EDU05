"""Offline preflight only. Negative flags require human review. No scoring, API or execution."""
import ast
from collections import Counter
from difflib import SequenceMatcher
import re

from .stage10.corpus import KINDS


def skeleton(source):
    """Identifier/constant-independent signal. Also handle invalid syntax."""
    try:
        tree=ast.parse(source)
    except (SyntaxError,ValueError,RecursionError):
        return tuple(re.findall(r'\w+|[^\w\s]',re.sub(r'\w+','id',source)))
    return tuple(type(node).__name__ for node in ast.walk(tree))


def audit_split(history, proposed, threshold=0.90):
    """All candidates including rejected and development items belong in history."""
    denied={r["family"] for r in history}
    seen={(p["origin"],p["original_id"]) for r in history if (p:=r.get("provenance"))}
    signatures=[skeleton(r["source"]) for r in history]
    reasons={}
    ids=set()
    kinds=Counter()
    origins=Counter()
    for row in proposed:
        ident=row["id"]
        if ident in ids:
            raise ValueError("duplicate candidate id")
        ids.add(ident)
        flags=[]
        p=row.get("provenance",{})
        origin=p.get("kind")
        identity=(p.get("origin"),p.get("original_id"))
        if not row.get("family") or row["family"] in denied:
            flags.append("family_overlap_or_missing")
        if not all(identity) or identity in seen:
            flags.append("source_overlap_or_missing")
        if origin not in ("constructed_assisted","public_benchmark"):
            flags.append("unknown_origin")
        if origin=="public_benchmark" and not all(p.get(k) for k in ("revision","license","source_sha256","adaptation")):
            flags.append("incomplete_public_provenance")
        if row.get("kind") not in KINDS:
            flags.append("invalid_category")
        if row.get("review")!="approved_human" or not row.get("review_receipt"):
            flags.append("human_review_pending")
        sig=skeleton(row["source"])
        if not sig or sig in signatures:
            flags.append("same_structure_or_empty")
        elif any(SequenceMatcher(None,sig,previous,autojunk=False).ratio()>=threshold
                 for previous in signatures if 2*min(len(sig),len(previous))>=threshold*(len(sig)+len(previous))):
            flags.append("similar_structure")
        if flags:
            reasons[ident]=flags
        else:
            origins[origin]+=1
            kinds[row["kind"]]+=1
        signatures.append(sig)
        seen.add(identity)
    return {"flagged":reasons,"unflagged_by_type":dict(kinds),"unflagged_by_origin":dict(origins),
            "mechanical_minimum":bool(history) and sum(kinds.values())>=200 and len(origins)==2 and set(kinds)==set(KINDS),
            "frozen":False}

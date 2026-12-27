"""Diagnostic-only capability scan. Never imported by either controller."""
from hashlib import sha256
from time import monotonic

from packages.programming.assignments import JsonAssignmentCatalog, run_tests
from packages.programming.docker_sandbox import DockerSandbox
from packages.programming.hypothesis import isolated_variant
from packages.programming.static_analysis import analyze_source
from packages.programming.verification import sites, prepare, syntax_line, compare
from .pilot_cases import bank
from .stage10.corpus import dump


def options(source):
    findings=analyze_source(source).diagnostics
    for d in findings:
        if d.rule=="E000":
            yield dict(probe="syntax",line=d.line)
            return
    for site in sites(source)[:24]:
        for probe in site["options"]:
            yield dict(probe=probe,site=site["site"],line=site["line"])
    for key in ("dict_default","mutable_default","lowercase","even_parity","reverse_slice"):
        for line in range(1,len(source.splitlines())+1):
            c=dict(line=line,probe=key)
            if isolated_variant(source,c):
                yield c


def scan():
    engine=DockerSandbox.from_environment()
    surfaces, labels=bank()
    for s in surfaces:
        k, source = s["id"], s["source"]
        a=JsonAssignmentCatalog.decode(k,dict(id=k,origin="pilot",cases=labels[k]["cases"]))
        def test(code):
            return {r.case_id:r.status for r in run_tests(engine,a,code).cases}
        before=test(source)
        for c in options(source):
            for version in ("new","legacy"):
                start=monotonic()
                row=dict(task=k,verifier=version,candidate=c,original=before)
                if c["probe"]=="syntax":
                    assert syntax_line([{"code":"E000","line":c["line"]}],before)
                    row.update(status="supported",reason="syntax_observed")
                else:
                    variant=prepare(source,c).source if version=="new" else isolated_variant(source,c)
                    if not variant or variant==source:
                        row.update(status="skipped",reason="no_variant")
                    else:
                        after=test(variant)
                        status, reason, fixed, lost=compare(before,after,len(set(t.stdin for t in a.cases)))
                        row.update(after=after,status=status,reason=reason,sha256=sha256(variant.encode()).hexdigest())
                row["ms"]=round((monotonic()-start)*1000,1)
                print(dump(row),flush=True)


if __name__=="__main__":
    scan()

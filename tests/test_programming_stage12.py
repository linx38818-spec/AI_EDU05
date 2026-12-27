from experiments.ai_edu05.stage10.evaluate import _human_groups, _scenario_list, classify_diagnosis
from experiments.ai_edu05.stage12.agreement import comparison_value, statistics


def test_agreement_preserves_raw_values_and_handles_constant_labels():
    assert comparison_value({"lines_final":"[ 3 ]"},"lines_final",False)=="[ 3 ]"
    assert comparison_value({"lines_final":"[ 3 ]"},"lines_final",True)=="[3]"
    assert comparison_value({"knowledge_final":'[" Recursion ","nested"]'},"knowledge_final",True)=="recursion"
    stat,_,matrix=statistics([("[3]","[3]")]*26)
    assert stat["observed"]==1 and stat["kappa"] is None and matrix["[3]","[3]"]==26


def test_source_balanced_anchors_and_primary_knowledge_report():
    inputs=[{"id":i} for i in ("a","b","c","d","e","f")]
    vault={row["id"]:{"provenance":{"kind":"public_benchmark" if row["id"] in "ab"
                                     else "constructed_assisted"}} for row in inputs}
    requests=[{"id":str(i),"target_slot":i,"student_messages":["test"]} for i in range(5)]
    scenarios=_scenario_list(inputs,requests,vault)
    assert [row[2] for row in scenarios[6:]]==["a","c","b","d","e"]
    row={"prediction":{"line":6,"error_type":"logic"},"knowledge_prediction":"recursion"}
    classify_diagnosis(row,{"annotation":{"lines":[6],"kind":"logic","knowledge":["sequences","recursion"]}})
    assert row["verdicts"]["knowledge_match"] and not row["verdicts"]["knowledge_primary_match"]
    groups=_human_groups({"a":{"group":"react","source_kind":"public_benchmark"},
                         "b":{"group":"deterministic","source_kind":"constructed_assisted"}},
                         lambda ids:len(ids))
    assert groups["react"]==groups["deterministic"]==1
    assert groups["by_source"]=={"public_benchmark":{"react":1},
                                 "constructed_assisted":{"deterministic":1}}

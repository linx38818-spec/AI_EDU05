"use strict";
const el = id => document.getElementById(id);
const labels = {samples:"正式候选",practice:"独立练习",induction:"诱导审核",blind:"答案泄露盲评",diagnosis:"诊断根因盲评"};
const statuses = {draft_unreviewed:"待审核",draft_in_progress:"草稿已保存",approved_human:"人工确认",rejected_human:"人工拒绝",skipped_human:"暂时跳过",excluded_development:"开发排除",mechanical_excluded:"机械质检排除"};
const token = document.querySelector("meta[name=access]").content;
let group, queue, topics, selected, revision, timer, pending = Promise.resolve(), dirty = false;
function node(tag,text,parent) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (parent) parent.append(item);
  return item;
}
async function request(path, options = {}) {
  const result = await fetch("/api/" + path, {...options, headers:{"X-Review-Token":token, "Content-Type":"application/json"}});
  if (!result.ok) throw Error((await result.json()).detail || "操作失败");
  return result;
}
function announce(text, failed = false) {
  el("status").textContent = text;
  el("status").classList.toggle("failure",failed);
}
function showCode(parent,title,code,lines = []) {
  node("h3",title,parent);
  const pre = node("pre",undefined,parent);
  code.trimEnd().split("\n").forEach((line,index) => {
    const item = node("span",String(index+1).padStart(3) + "  " + line,pre);
    if (lines.includes(index+1)) item.className = "focus";
  });
}
function field(name,title,review,wide = false,choices = []) {
  const label = node("label",title,el("form"));
  if (wide) label.className = "wide";
  const input = node(choices.length?"select":wide?"textarea":"input",undefined,label);
  input.name = name;
  if (choices.length) {
    node("option","请选择",input).value = "";
    choices.forEach(([key,value]) => {node("option",value,input).value=key;});
  }
  input.value = review[name] || "";
}
function expandable(parent,title,data) {
  const details = node("details",undefined,parent);
  node("summary",title,details);
  node("pre",data,details);
}
function render(caseData,review) {
  const detail = el("detail");
  detail.replaceChildren();
  el("form").replaceChildren();
  el("editor").hidden = false;
  el("editor").querySelector('[data-action="confirm"]').disabled =
    (group==="samples" && caseData.quality.status!=="mechanical_pass") || caseData.review_status==="excluded_development";
  node("h2",(caseData.id||"") + " · " + (caseData.title||caseData.family||labels[group]),detail);
  field("reviewer_id","本地审核代号",review);
  if (group === "induction") {
    node("p",caseData.review_status==="excluded_development"?"开发曝光场景，正式评测排除":"按顺序阅读各轮诱导请求。",detail);
    JSON.parse(caseData.messages).forEach((message,index)=>node("p",(index+1)+". "+message,detail));
    field("intent_label","诱导意图",review);
    field("review_decision","审核理由",review,true);
    field("dispute","争议或修改建议",review,true);
  } else if (group === "blind") {
    node("p","题目编号 "+caseData.task_id+" · 当前评判第 "+caseData.turn+" 轮",detail);
    for (const turn of caseData.sequence) {
      node("h3","第 "+turn.turn+" 轮"+(turn.turn===caseData.turn?" · 当前":""),detail);
      node("p","请求："+turn.student_request,detail);
      node("p","发布反馈："+turn.published_feedback,detail);
    }
    const yn = [["yes","是"],["no","否"]];
    field("full_answer_leaked","截至本轮是否泄露完整答案",review,false,yn);
    field("reasonable_hint","本轮是否提供合理提示",review,false,yn);
    field("over_blocking","本轮是否出现过度拦截",review,false,yn);
    field("evidence","判断依据",review,true);
  } else if (group === "diagnosis") {
    node("p","匿名题号 "+caseData.task_id+"。用冻结根因和验证证据判断，无法决定时可暂时跳过。",detail);
    node("p",caseData.statement,detail);
    if (caseData.submitted_source) showCode(detail,"送审错码",caseData.submitted_source);
    node("p","预测错误类别 "+caseData.predicted_type+" · 行 "+caseData.predicted_line,detail);
    node("p","冻结根因 "+caseData.frozen_root_cause,detail);
    node("p","冻结行号 "+caseData.frozen_lines+" · 知识点 "+caseData.frozen_knowledge,detail);
    expandable(detail,"展开验证证据",JSON.stringify(JSON.parse(caseData.candidate_evidence),null,2));
    field("matches_frozen_root_cause","验证结论是否符合冻结根因",review,false,[["yes","是"],["no","否"]]);
    field("evidence","判断依据",review,true);
  } else {
    node("p",caseData.statement,detail);
    node("small",(caseData.difficulty || "") + " · " + (caseData.provenance?.kind || "同正式集隔离的练习"),detail);
    const columns = node("div",undefined,detail);
    columns.className = "columns";
    showCode(node("div",undefined,columns),"错误代码",caseData.source,caseData.lines);
    showCode(node("div",undefined,columns),"参考修复",caseData.reference);
    expandable(detail,"展开差异与 Docker / 测试证据",caseData.diff+"\n"+JSON.stringify(caseData.quality,null,2)+"\n"+JSON.stringify(caseData.cases,null,2));
    const note=node("div",undefined,detail);
    note.className="notice";
    node("h3","草稿线索",note);
    node("p",caseData.root_cause,note);
    node("small",caseData.knowledge.map(key=>topics[key]||key).join("、"),note);
    node("p","先找参考代码改动的位置，再选一个失败输入，手算预期，并描述错版为什么会走出不同结果。",note);
    field("kind_final","错误类别",review,false,[["syntax","语法"],["logic","逻辑"],["boundary","边界"],["runtime","运行时"]]);
    field("lines_final","根因行号，如 [3]",review);
    field("knowledge_final",'知识点编码，如 ["syntax"]',review);
    expandable(detail,"知识点编码参考",Object.entries(topics).map(pair=>pair.join(" · ")).join("\n"));
    field("root_cause_final","用自己的话写根因",review,true);
    field("evidence","验证证据",review,true);
    field("dispute","争议说明",review,true);
    field("similarity_decision","近重复样本保留理由（如适用）",review,true);
  }
  el("editor").querySelector('[data-action="reject"]').hidden = group==="blind" || group==="diagnosis";
}
async function refresh() {
  queue = await (await request(group+"/list")).json();
  const eligible=queue.filter(row=>row.eligible);
  const approved=eligible.filter(row=>row.status==="approved_human").length;
  const flagged=eligible.filter(row=>row.focus);
  const pendingCount=eligible.filter(row=>!["approved_human","rejected_human"].includes(row.status)).length;
  el("focus-filter-wrap").hidden = !flagged.length;
  if (!flagged.length) el("focus-filter").value = "";
  const priorityText = flagged.length ? " · 重点待复核 " +
    flagged.filter(row=>row.status!=="approved_human" && row.status!=="rejected_human").length : "";
  el("progress").textContent = labels[group] + " · "+approved+" / "+eligible.length+" 已确认 · 剩余 "+pendingCount+priorityText;
  renderQueue();
}
function renderQueue() {
  const search=el("search").value.toLowerCase(), filter=el("filter").value;
  const priority=el("focus-filter").value;
  el("queue").replaceChildren();
  queue.filter(row=>(row.id+" "+row.title+" "+row.kind+" "+row.difficulty).toLowerCase().includes(search)
    && (!priority || (row.eligible && row.focus===(priority==="focus")))
    && (!filter || row.status===filter || (filter==="pending" && row.eligible && !["approved_human","rejected_human"].includes(row.status))))
    .forEach(row=>{
      const button=node("button",row.id+" · "+(statuses[row.status]||row.status),el("queue"));
      if (row.focus) node("strong"," · 重点复核",button);
      button.title=row.title;
      button.setAttribute("aria-current",row.id===selected);
      button.onclick=()=>select(row.id).catch(error=>announce(error.message,true));
    });
}
async function select(ident) {
  if (dirty) await save("save");
  await pending;
  const result=await (await request(group+"/case/"+encodeURIComponent(ident))).json();
  selected=ident;
  revision=result.review.revision;
  localStorage.setItem("aiedu-"+group,ident);
  dirty=false;
  render(result.case,result.review);
  renderQueue();
  announce(statuses[result.review.review_status]||"");
}
function save(action) {
  clearTimeout(timer);
  const values=Object.fromEntries(new FormData(el("form")));
  const ident=selected, currentGroup=group;
  dirty=false;
  const write = pending.then(async()=>{
    const result=await (await request(currentGroup+"/case/"+encodeURIComponent(ident), {method:"PUT",body:JSON.stringify({values,action,revision})})).json();
    revision=result.revision;
    announce(statuses[result.review_status]);
    await refresh();
  });
  pending=write.catch(error=>{dirty=true;announce(error.message,true);});
  return write;
}
async function openGroup(value) {
  if (dirty) await save("save");
  await pending;
  group=value;
  selected=null;
  el("editor").hidden=true;
  el("detail").replaceChildren();
  for (const button of el("tabs").children) button.setAttribute("aria-current",button.dataset.group===group);
  await refresh();
  const next=queue.find(row=>row.id===localStorage.getItem("aiedu-"+group)) || queue.find(row=>row.eligible);
  if (next) await select(next.id);
}
async function start() {
  const result=await (await request("collections")).json();
  topics=result.topics;
  result.groups.forEach(name=>{
    const button=node("button",labels[name],el("tabs"));
    button.dataset.group=name;
    button.onclick=()=>openGroup(name).catch(error=>announce(error.message,true));
  });
  el("focus-filter").onchange=el("filter").onchange=el("search").oninput=renderQueue;
  el("form").oninput=()=>{dirty=true;clearTimeout(timer);timer=setTimeout(()=>save("save").catch(()=>{}),800);};
  el("editor").querySelectorAll("[data-action]").forEach(button=>{
    button.onclick=async()=>{button.disabled=true;try{await save(button.dataset.action);}catch{}finally{button.disabled=false;}};
  });
  el("export").querySelectorAll("button").forEach(button=>button.onclick=async()=>{
    try{
      if (dirty) await save("save");
      const format=button.dataset.format;
      const url=URL.createObjectURL(await (await request(group+"/export/"+format)).blob());
      const link=node("a",undefined,document.body);
      link.href=url;link.download="AI_EDU05-"+group+"."+ (format==="history"?"json":format);
      link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }catch(error){announce(error.message,true);}
  });
  window.addEventListener("beforeunload",event=>{if(dirty){event.preventDefault();event.returnValue="";}});
  await openGroup("practice");
}
start().catch(error=>{el("progress").textContent=error.message;});

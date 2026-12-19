"use strict";

const ui = (id) => document.getElementById(id);
const STAGES = {collect: "收集", diagnose: "诊断", hypothesize: "生成假设",
  verify: "工具验证", select_hint: "分级", express: "组织提示", done: "完成"};
const MODES = {offline_mcp: "离线模型 · MCP", offline_static: "仅静态分析",
  deepseek: "DeepSeek · MCP", deepseek_fallback: "DeepSeek 不可用或证据不足"};
const EXECUTION = {paired_tests: "Docker 原稿与副本", baseline_tests: "Docker 原稿测试",
  docker_partial: "Docker 执行未完成", static_only: "仅静态分析"};
const MODELS = {deepseek: "DeepSeek", deepseek_fallback: "DeepSeek 降级",
  mock: "本机 Mock", not_used: "未调用模型"};
const STATUSES = {supported: "工具证据支持", refuted: "复测未支持该假设",
  uncertain: "证据不足", no_failure: "现有用例未复现失败"};
const CASES = {passed: "通过", assertion_failed: "输出与预期不同",
  runtime_error: "运行错误", timeout: "超时", memory_limit: "内存超限", output_limit: "输出超限"};
let token = "";
let questions = [];
let session = null;

async function request(method, body) {
  const response = await fetch("/api/programming-workbench", {
    method, cache: "no-store",
    headers: {"X-Auth-Token": token, "Content-Type": "application/json"},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "工作台暂时不可用。");
  return data;
}

function resetDialogue() {
  session = null;
  ui("dialogue").replaceChildren();
  ui("message").value = "";
  ui("evidence").hidden = true;
  ui("status").textContent = "";
}

function selectQuestion() {
  const question = questions[ui("assignment").selectedIndex];
  ui("statement").textContent = question.statement;
  ui("source").value = question.source;
  resetDialogue();
}

function list(id, texts) {
  ui(id).replaceChildren(...texts.map((text) => Object.assign(document.createElement("li"), {textContent: text})));
}

function entry(role, heading, text) {
  const item = document.createElement("li");
  item.className = role;
  const label = Object.assign(document.createElement("strong"), {textContent: heading});
  const message = Object.assign(document.createElement("p"), {textContent: text});
  item.append(label, message);
  ui("dialogue").append(item);
}

function showResult(result, message) {
  session = result.session_id;
  entry("student", "我 · 第 " + result.turn + " 轮", message || "提交 Python 代码");
  entry("tutor", "辅导 · 提示级别 " + result.hint_level, result.hint);
  const position = result.diagnosis?.line;
  ui("diagnosis").textContent = STATUSES[result.status] + (position ? " · 第 " + position + " 行" : "");
  const counts = result.case_count === null ? "测试未完成" : "原稿用例 " + result.baseline_count + "/" + result.case_count;
  const runtime = result.execution ? [EXECUTION[result.execution], MODELS[result.model_source]].join(" · ")
    : (MODES[result.mode] || result.mode);
  ui("counts").textContent = counts + " · " + runtime + " · " + result.interaction_id.slice(0, 8);
  list("findings", result.findings.map((row) => "静态规则 " + row.code + " · 第 " + row.line + " 行"));
  list("tests", result.tests.map((row) => row.case_id + " · " + (CASES[row.status] || row.status)));
  list("stages", result.stages.map((stage) => STAGES[stage] || stage));
  ui("evidence").hidden = false;
}

ui("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  const input = ui("token");
  button.disabled = true;
  ui("workspace").hidden = true;
  token = input.value.trim();
  input.value = "";
  try {
    const data = await request("GET");
    questions = data.items;
    if (!questions.length) throw new Error("没有可用练习。");
    ui("assignment").replaceChildren(...questions.map((q) => new Option(q.title, q.id)));
    ui("model-mode").textContent = {deepseek: "预置错例可使用 DeepSeek", config_unavailable: "模型配置不可用 · 离线模式",
      offline: "离线模式"}[data.model_mode];
    selectQuestion();
    ui("workspace").hidden = false;
  } catch (error) {
    ui("status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

ui("assignment").addEventListener("change", selectQuestion);
ui("restart").addEventListener("click", resetDialogue);
ui("attempt").addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = ui("message").value.trim();
  const controls = ["submit", "restart", "assignment", "source", "message"].map(ui);
  const loginButton = ui("login").querySelector("button");
  for (const element of [...controls, loginButton]) element.disabled = true;
  ui("status").textContent = "正在收集工具证据…";
  try {
    const result = await request("POST", {assignment_id: ui("assignment").value,
      source: ui("source").value, message, session_id: session});
    showResult(result, message);
    ui("message").value = "";
    ui("status").textContent = "";
  } catch (error) {
    ui("status").textContent = error.message;
  } finally {
    for (const element of [...controls, loginButton]) element.disabled = false;
  }
});

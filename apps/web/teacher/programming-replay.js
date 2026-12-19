"use strict";

const byId = (id) => document.getElementById(id);
const labels = {
  transition: "阶段转移", tool: "工具结果", tool_error: "工具异常", model_request: "请求候选",
  model_result: "候选假设", isolated_copy: "隔离副本", verification: "验证结论",
  hint_selected: "提示等级", leakage_check: "泄露检查", feedback: "反馈阶段",
  thought: "决策意图", action: "动作", observation: "观察", error: "异常",
  conclusion: "候选诊断", published_feedback: "最终辅导反馈",
  model_usage: "模型用量", transport: "工具连接", student_focus: "追问主题",
  run_context: "本轮运行来源",
};
const displayTime = new Intl.DateTimeFormat("zh-CN", {
  dateStyle: "short", timeStyle: "medium", timeZone: "Asia/Shanghai",
});
let token = "";
let requestVersion = 0;

async function request(suffix = "") {
  const response = await fetch("/api/programming-replay" + suffix, {
    headers: {"X-Auth-Token": token}, cache: "no-store",
  });
  if (!response.ok) throw new Error("会话不可访问。请核对教师身份、班级及演示配置。");
  return response.json();
}

async function show(item, button) {
  const version = ++requestVersion;
  byId("detail").hidden = true;
  byId("status").textContent = "正在加载会话…";
  for (const row of byId("sessions").querySelectorAll("button")) {
    row.setAttribute("aria-pressed", String(row === button));
  }
  try {
    const run = await request("/" + encodeURIComponent(item.run_id));
    if (version !== requestVersion) return;
    byId("assignment").textContent = run.assignment_id;
    byId("metadata").textContent = [
      run.run_id, run.session_id ? "会话 " + run.session_id.slice(0, 8) : run.agent,
      run.turn ? "第 " + run.turn + " 轮" : "", displayTime.format(new Date(run.created_at + "Z")),
    ].join(" · ");
    byId("turns").replaceChildren(...(run.turns || []).map((turn) => {
      const control = document.createElement("button");
      control.type = "button";
      control.className = "quiet";
      control.textContent = "第 " + turn.turn + " 轮";
      control.disabled = turn.run_id === run.run_id;
      control.onclick = () => show(turn);
      return control;
    }));
    byId("source").textContent = run.source;
    byId("steps").replaceChildren(...run.steps.map((row) => {
      const {kind, sequence, elapsed_ms, ...data} = row;
      const entry = document.createElement("li");
      const head = document.createElement("strong");
      head.textContent = labels[kind] || kind;
      const body = document.createElement("pre");
      body.textContent = data.message || (Object.keys(data).length ? JSON.stringify(data, null, 2) : "");
      entry.append(head);
      if (Number.isFinite(elapsed_ms)) {
        const time = document.createElement("time");
        time.textContent = " · " + elapsed_ms + " ms";
        entry.append(time);
      }
      if (body.textContent) entry.append(body);
      return entry;
    }));
    byId("status").textContent = "";
    byId("detail").hidden = false;
  } catch (error) {
    if (version === requestVersion) byId("status").textContent = "无法读取该会话。";
  }
}

async function load(value) {
  token = value;
  const version = ++requestVersion;
  byId("layout").hidden = true;
  byId("detail").hidden = true;
  byId("sessions").replaceChildren();
  byId("status").textContent = "正在加载授权会话…";
  try {
    const {items} = await request();
    if (version !== requestVersion) return;
    for (const item of items) {
      const row = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-pressed", "false");
      button.textContent = item.assignment_id + " · " + (item.turn ? "第 " + item.turn + " 轮" : item.agent)
        + " · " + item.run_id.slice(0, 8);
      button.onclick = () => show(item, button);
      row.append(button);
      byId("sessions").append(row);
    }
    byId("status").textContent = items.length ? "" : "当前班级暂无会话。";
    byId("layout").hidden = false;
  } catch (error) {
    if (version === requestVersion) byId("status").textContent = "无法加载。请核对教师身份及演示配置。";
  }
}

byId("login").addEventListener("submit", (event) => {
  event.preventDefault();
  const value = byId("token").value.trim();
  byId("token").value = "";
  if (value) load(value);
});
byId("lookup").addEventListener("submit", (event) => {
  event.preventDefault();
  show({run_id: byId("run-id").value.trim()});
});
const inherited = localStorage.getItem("aiedu.token");
if (inherited && inherited.startsWith("teacher:")) load(inherited);

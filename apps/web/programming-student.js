"use strict";

const ui = (id) => document.getElementById(id);
let token = "";
let questions = [];
let revision = 0;

async function request(method, body) {
  const response = await fetch("/api/programming-student", {
    method, headers: {"X-Auth-Token": token, "Content-Type": "application/json"},
    cache: "no-store", body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw new Error(response.status);
  return response.json();
}

function showQuestion() {
  const question = questions[ui("assignment").selectedIndex];
  ui("statement").textContent = question.statement;
  ui("source").value = question.source;
  ui("feedback").hidden = true;
}

ui("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  const expected = ++revision;
  token = ui("token").value.trim();
  ui("token").value = "";
  ui("workspace").hidden = true;
  ui("feedback").hidden = true;
  try {
    const data = await request("GET");
    if (expected !== revision) return;
    questions = data.items;
    ui("assignment").replaceChildren(...questions.map((question) => new Option(question.title, question.id)));
    if (!questions.length) return;
    showQuestion();
    ui("submit").disabled = false;
    ui("workspace").hidden = false;
    ui("status").textContent = "已加载虚构开发题。";
  } catch (error) {
    if (expected === revision) ui("status").textContent = "无法加载题库，请核对演示身份和启用配置。";
  }
});

ui("assignment").addEventListener("change", () => {
  revision += 1;
  ui("submit").disabled = false;
  showQuestion();
});

ui("attempt").addEventListener("submit", async (event) => {
  event.preventDefault();
  const expected = ++revision;
  ui("submit").disabled = true;
  ui("feedback").hidden = true;
  ui("status").textContent = "正在调用本地工具…";
  try {
    const data = await request("POST", {assignment_id: ui("assignment").value, source: ui("source").value});
    if (expected !== revision) return;
    ui("hint").textContent = data.hint;
    ui("outcome").textContent = "互动 " + data.interaction_id.slice(0, 8)
      + " · 提示等级 " + data.hint_level
      + (data.case_count === null ? "" : " · 已通过用例 " + data.baseline_count + "/" + data.case_count);
    ui("feedback").hidden = false;
    ui("status").textContent = "";
  } catch (error) {
    if (expected === revision) ui("status").textContent = "提交暂时无法处理，请核对本地 Docker。";
  } finally {
    if (expected === revision) ui("submit").disabled = false;
  }
});

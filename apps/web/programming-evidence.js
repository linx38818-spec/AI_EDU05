"use strict";

const element = (tag, text) => Object.assign(document.createElement(tag), {textContent: text});
const rate = (value) => (100 * value).toFixed(0) + "%";
const decimal = (value) => Number(value).toFixed(2);
const METRICS = [
  ["独立作业", "unique_assignments"], ["运行次数", "runs"],
  ["定位匹配（草案）", "location_match_draft", rate], ["严格匹配（草案）", "strict_match_draft", rate],
  ["验证覆盖率", "verification_coverage", rate], ["已验证一致（草案）", "verification_consistency_draft", rate],
  ["不确定比例", "uncertain_rate", rate], ["最终提示检测标志数", "published_detector_flags"],
  ["平均 MCP 调用数", "mean_tools", decimal], ["P95（毫秒）", "p95_ms", decimal],
  ["模型调用尝试数", "model_attempts"], ["输入 Token", "input_tokens"], ["输出 Token", "output_tokens"],
  ["每次运行费用估计（CNY）", "estimated_cost_per_run"], ["复现率", "reproducibility", rate],
];

function renderDataset(dataset) {
  const section = element("section", "");
  section.className = "panel dataset";
  section.append(element("h2", dataset.label));
  const scroll = element("div", "");
  scroll.className = "table-scroll";
  const table = element("table", "");
  const head = table.createTHead().insertRow();
  ["指标", "确定性编排", "ReAct"].forEach((text) => head.append(element("th", text)));
  const body = table.createTBody();
  for (const [label, key, format = String] of METRICS) {
    const row = body.insertRow();
    row.append(element("th", label));
    for (const group of ["deterministic", "react"]) {
      const value = dataset.groups[group][key];
      const text = dataset.id.startsWith("mock") && key === "estimated_cost_per_run" ? "无 API 费用"
        : value === null ? "待评测" : format(value);
      row.append(element("td", text));
    }
  }
  scroll.append(table);
  section.append(scroll, element("p", "证据文件 · " + dataset.evidence));
  return section;
}

async function load() {
  const status = document.getElementById("status");
  try {
    const response = await fetch("/api/programming-evidence", {cache: "no-store"});
    if (!response.ok) throw new Error();
    const data = await response.json();
    document.getElementById("datasets").replaceChildren(...data.datasets.map(renderDataset));
    document.getElementById("formal").replaceChildren(...data.formal.map((row) => element("li", row.target + " · " + row.status)));
    if (!data.datasets.length) status.textContent = "当前缺少本地归档。";
  } catch {
    status.textContent = "暂时无法读取实验归档。";
  }
}

load();

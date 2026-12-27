import { SpatialView } from "./ui_spatial.js";

const key = decodeURIComponent(location.hash.slice(1)) || sessionStorage.getItem("quest-key") || "";
if (key) sessionStorage.setItem("quest-key", key);
history.replaceState(null, "", location.pathname + location.search);
const el = (id) => document.getElementById(id);
let vr = null,
  ws = null,
  reference,
  gl,
  layer,
  view,
  ticket = "",
  seq = 0,
  reply = null,
  lastAck = 0,
  lastPress = "",
  starting = false;
let reconnectTimer = null;
let authenticated = false,
  teleopAvailable = false,
  passthrough = false,
  polling = false,
  pollTimer = null;
const recordingLabels = {
  idle: "未录制",
  starting: "正在启动原厂录制",
  recording: "录制中",
  stopping: "正在结束录制",
  processing: "整理文件中",
  saved: "已保存",
  saved_with_warnings: "已保存 · 请检查数据提示",
  error: "采集异常",
};
let recordsSignature = "",
  recordsLoading = false;
const selectedEpisodes = new Set();
let jobsSignature = "";
const episodeDrafts = new Map();
const selectedExports = new Set();
let lastExports = [],
  samplePage = 0,
  exportPage = 0,
  visibleSamples = [],
  visibleExports = [],
  deletePending = null;
const pageSize = 20;
function pagination(id, page, total, change) {
  const container = el(id);
  container.replaceChildren();
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const previous = node("button", "button secondary", "上一页"),
    next = node("button", "button secondary", "下一页");
  previous.disabled = page === 0;
  next.disabled = page + 1 >= pages;
  previous.onclick = () => change(page - 1);
  next.onclick = () => change(page + 1);
  container.append(
    previous,
    node("span", "", String(page + 1) + " / " + pages + " 页 · 每页 " + pageSize + " 条"),
    next,
  );
}
function updateExportSelection() {
  el("exportSelectionCount").textContent = selectedExports.size + " 条已选择";
  el("deleteExports").disabled = !selectedExports.size;
}
function requestDelete(kind, ids) {
  if (!ids.length) return;
  deletePending = { kind, ids };
  const rows = kind === "samples" ? lastEpisodes : lastExports;
  el("deleteScope").textContent =
    kind === "samples"
      ? "永久删除 " + ids.length + " 条 Quest 原始样本及其逐条转换缓存。已完成导出保留。"
      : "永久删除 " + ids.length + " 个导出产物及任务记录。原始采集数据保留。";
  el("deleteItems").textContent = ids
    .map((id) => {
      const r = rows.find((r) => (kind === "samples" ? r.uid : r.delete_id) === id);
      return (r?.description || r?.name || id) + "\n" + id;
    })
    .join("\n\n");
  el("deleteResult").textContent = "";
  el("confirmDelete").disabled = false;
  el("cancelDelete").disabled = false;
  el("deleteDialog").showModal();
}
async function confirmDelete() {
  if (!deletePending) return;
  const { kind, ids } = deletePending;
  el("confirmDelete").disabled = true;
  el("cancelDelete").disabled = true;
  try {
    const result = await recordingRequest(
      kind === "samples" ? "/delete" : "/exports/delete",
      "POST",
      { ids },
    );
    for (const r of result.results)
      if (r.deleted) {
        (kind === "samples" ? selectedEpisodes : selectedExports).delete(r.id);
        if (kind === "samples") episodeDrafts.delete(r.id);
      }
    const failures = result.results.filter((r) => !r.deleted),
      count = result.results.length - failures.length;
    while (recordsLoading) await new Promise((resolve) => setTimeout(resolve, 40));
    recordsSignature = "";
    jobsSignature = "";
    await refreshRecordings();
    if (failures.length) {
      deletePending.ids = failures.map((r) => r.id);
      el("deleteResult").textContent =
        "已删除 " +
        count +
        " 条；以下未删除：\n" +
        failures.map((r) => r.id + "：" + r.error).join("\n");
      el("confirmDelete").disabled = false;
    } else {
      el("deleteDialog").close();
      showNotice("已删除 " + count + " 条数据");
    }
  } catch (error) {
    el("deleteResult").textContent = error.message;
    el("confirmDelete").disabled = false;
  } finally {
    el("cancelDelete").disabled = false;
  }
}

async function recordingRequest(path, method = "GET", body) {
  const response = await fetch("/api/recordings" + path, {
    method,
    cache: "no-store",
    headers: { Authorization: "Bearer " + key, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw Error(await response.text());
  return response.json();
}

let noticeTimer = null,
  lastEpisodes = [],
  sampleFilter = "all";
const openEpisodes = new Set(),
  openJobs = new Set();
const viewCopy = {
  workbench: ["WORKSPACE", "工作台", "连接设备，开始下一次采集。"],
  samples: ["COLLECTION", "采集样本", "查看、标注并整理你的采集记录。"],
  exports: ["EXPORTS", "导出任务", "跟进处理进度，下载可用的数据集。"],
};
function node(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text !== undefined) n.textContent = text;
  return n;
}
function badge(text, state) {
  const n = node("span", "badge", text);
  if (state) n.dataset.state = state;
  return n;
}
function switchView(name) {
  if (!viewCopy[name]) return;
  document.querySelectorAll("[data-page]").forEach((p) => (p.hidden = p.dataset.page !== name));
  document
    .querySelectorAll(".nav-button")
    .forEach((b) =>
      b.dataset.view === name
        ? b.setAttribute("aria-current", "page")
        : b.removeAttribute("aria-current"),
    );
  [el("viewEyebrow").textContent, el("viewTitle").textContent, el("viewSubtitle").textContent] =
    viewCopy[name];
  document.title = "Quest G01 · " + viewCopy[name][1];
  if (name === "samples") renderEpisodes();
  if (name === "exports" && authenticated)
    refreshExportJobs().catch((error) => showNotice(error.message, true));
  window.scrollTo({ top: 0, behavior: "instant" });
}
function showNotice(text, error = false) {
  clearTimeout(noticeTimer);
  el("recordingMessage").textContent = text;
  el("recordingMessage").dataset.state = error ? "bad" : "good";
  if (!error)
    noticeTimer = setTimeout(() => {
      if (el("recordingMessage").textContent === text) el("recordingMessage").textContent = "";
    }, 5000);
}
async function recordingAction(action) {
  clearTimeout(noticeTimer);
  el("recordingMessage").textContent = "处理中…";
  el("recordingMessage").dataset.state = "busy";
  try {
    const result = await action();
    showNotice(typeof result === "string" ? result : "已完成");
    recordsSignature = "";
    await refreshRecordings();
  } catch (error) {
    showNotice(error.message, true);
    if (el("exportDialog").open) el("exportError").textContent = error.message;
  }
}
function updateSelection() {
  const count = selectedEpisodes.size;
  el("selectionCount").textContent = count;
  el("deleteSamples").disabled = !count;
  el("openExport").disabled = !count;
  el("clearSelection").disabled = !count;
  el("exportSelectionSummary").textContent = "已选择 " + count + " 条样本";
}
function renderRecording(current) {
  const state = current.state,
    active = ["starting", "recording", "stopping", "processing"].includes(state);
  el("recordingBadge").textContent = recordingLabels[state] || state;
  el("recordingBadge").dataset.state =
    state === "error"
      ? "bad"
      : state === "saved_with_warnings" || (current.input_paused && state === "recording")
        ? "warn"
        : active || state === "saved"
          ? "good"
          : "";
  const seconds = Math.max(0, Math.floor(current.duration_s || 0));
  el("recordingDuration").textContent =
    String(Math.floor(seconds / 60)).padStart(2, "0") + ":" + String(seconds % 60).padStart(2, "0");
  el("recordingState").textContent =
    current.error ||
    (state === "recording" && current.input_paused
      ? "Quest 输入暂停，G01 继续采集"
      : state === "recording"
        ? "正在保存相机与机器人数据"
        : state === "idle"
          ? "进入工作区后按 Y 开始。"
          : recordingLabels[state] || state);
  el("recordingId").textContent = current.uid ? "样本 " + current.uid : "";
  el("stopRecording").disabled = !(
    ["starting", "recording", "error"].includes(state) &&
    (current.uid || state === "starting")
  );
}
async function refreshRecordings() {
  if (!authenticated || vr || recordsLoading) return;
  recordsLoading = true;
  try {
    const data = await recordingRequest("");
    await refreshExportJobs();
    renderRecording(data.current);
    lastEpisodes = data.episodes;
    el("sampleNavCount").textContent = lastEpisodes.length;
    const existing = new Set(lastEpisodes.map((r) => r.uid));
    for (const uid of selectedEpisodes) if (!existing.has(uid)) selectedEpisodes.delete(uid);
    updateSelection();
    const signature = JSON.stringify(data.episodes),
      active = document.activeElement;
    const editing =
      el("recordingsList").contains(active) && active?.matches('input[type="text"],select');
    if (signature !== recordsSignature && !editing) {
      recordsSignature = signature;
      renderEpisodes();
    }
  } catch (error) {
    el("recordingState").textContent = "采集状态暂不可用：" + error.message;
    el("recordingBadge").textContent = "状态待确认";
    el("recordingBadge").dataset.state = "warn";
  } finally {
    recordsLoading = false;
  }
}
function renderEpisodes() {
  const query = el("sampleSearch").value.trim().toLowerCase();
  const filtered = lastEpisodes.filter(
    (r) =>
      (sampleFilter === "all" || (r.label || "unmarked") === sampleFilter) &&
      (!query ||
        (r.description || "").toLowerCase().includes(query) ||
        r.uid.toLowerCase().includes(query)),
  );
  samplePage = Math.min(samplePage, Math.max(0, Math.ceil(filtered.length / pageSize) - 1));
  const rows = filtered.slice(samplePage * pageSize, (samplePage + 1) * pageSize);
  visibleSamples = rows;
  pagination("samplePagination", samplePage, filtered.length, (p) => {
    samplePage = p;
    renderEpisodes();
  });
  const focused = document.activeElement,
    focusUid = focused?.closest(".sample-row")?.dataset.uid,
    focusKey = focused?.dataset.focusKey;
  el("sampleListCount").textContent =
    filtered.length +
    " 条样本" +
    (filtered.length !== lastEpisodes.length ? " / 共 " + lastEpisodes.length + " 条" : "");
  const list = el("recordingsList");
  list.replaceChildren();
  list.className = rows.length ? "sample-list" : "";
  if (!rows.length) {
    const empty = node("div", "empty-state");
    empty.append(
      node("div", "empty-icon", "▦"),
      node("h3", "", lastEpisodes.length ? "没有匹配的样本" : "还没有采集样本"),
      node(
        "p",
        "",
        lastEpisodes.length
          ? "试试其他任务说明、编号或标注筛选。"
          : "进入工作区，按 Y 开始你的第一次采集。",
      ),
    );
    list.append(empty);
    return;
  }
  for (const row of rows) {
    const card = node("article", "sample-row");
    card.dataset.uid = row.uid;
    const main = node("div", "sample-main"),
      checkbox = node("input", "sample-select");
    checkbox.type = "checkbox";
    checkbox.dataset.focusKey = "pick";
    const busy = ["starting", "recording", "stopping", "processing"].includes(row.state);
    checkbox.checked = selectedEpisodes.has(row.uid);
    checkbox.disabled = busy;
    checkbox.setAttribute("aria-label", "选择样本 " + row.uid);
    checkbox.onchange = () => {
      checkbox.checked ? selectedEpisodes.add(row.uid) : selectedEpisodes.delete(row.uid);
      updateSelection();
    };
    const identity = node("div");
    identity.append(
      node("h3", "sample-title", row.description || "未命名样本"),
      node(
        "div",
        "sample-meta",
        new Date(row.started_ns / 1e6).toLocaleString("zh-CN", {
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
        }) +
          " · " +
          (row.frames || 0) +
          " 帧 · " +
          (row.validation?.camera_count ?? "—") +
          " 路相机",
      ),
    );
    const mark =
      row.state === "error"
        ? badge("采集异常", "bad")
        : busy
          ? badge(recordingLabels[row.state] || row.state, "warn")
          : badge(
              { success: "成功", failed: "失败", unmarked: "待标注" }[row.label || "unmarked"] ||
                "待标注",
              row.label === "success" ? "good" : row.label === "failed" ? "bad" : "",
            );
    const toggle = node("button", "sample-open", "详情 ↗");
    toggle.dataset.focusKey = "toggle";
    toggle.setAttribute("aria-label", "样本详情 " + row.uid);
    const expanded = node("div", "sample-expanded");
    expanded.id = "sample-" + row.uid;
    expanded.hidden = !openEpisodes.has(row.uid);
    toggle.setAttribute("aria-controls", expanded.id);
    toggle.setAttribute("aria-expanded", String(!expanded.hidden));
    toggle.onclick = () => {
      expanded.hidden = !expanded.hidden;
      expanded.hidden ? openEpisodes.delete(row.uid) : openEpisodes.add(row.uid);
      toggle.setAttribute("aria-expanded", String(!expanded.hidden));
      toggle.textContent = expanded.hidden ? "详情 ↗" : "收起 ↑";
    };
    if (!expanded.hidden) toggle.textContent = "收起 ↑";
    const rowActions = node("div", "sample-actions"),
      remove = node("button", "button danger", "删除");
    remove.setAttribute("aria-label", "删除样本 " + row.uid);
    remove.disabled =
      !["saved", "saved_with_warnings"].includes(row.state) || row.source !== "quest";
    remove.onclick = () => requestDelete("samples", [row.uid]);
    rowActions.append(toggle, remove);
    main.append(checkbox, identity, mark, rowActions);
    expanded.append(node("div", "sample-id", row.uid));
    const warnings = [row.error, ...(row.validation?.warnings || [])].filter(Boolean);
    if (warnings.length)
      identity.append(node("span", "sample-hint", warnings.length + " 项检查提示"));
    if (warnings.length) {
      const warning = node("div", "warning-note");
      warning.append(
        node("strong", "", warnings.length + " 项检查提示"),
        node("div", "", warnings.join("；")),
      );
      expanded.append(warning);
    }
    const fields = node("div", "sample-fields"),
      description = node("input"),
      label = node("select");
    description.type = "text";
    description.maxLength = 1000;
    description.setAttribute("aria-label", "样本任务说明");
    description.dataset.focusKey = "description";
    label.setAttribute("aria-label", "样本结果");
    label.dataset.focusKey = "label";
    for (const [value, text] of [
      ["unmarked", "待标注"],
      ["success", "成功"],
      ["failed", "失败"],
    ]) {
      const o = node("option", "", text);
      o.value = value;
      label.append(o);
    }
    const draft = episodeDrafts.get(row.uid);
    description.value = draft?.description ?? row.description ?? "";
    label.value = draft?.label ?? row.label ?? "unmarked";
    const remember = () =>
      episodeDrafts.set(row.uid, { description: description.value, label: label.value });
    description.oninput = remember;
    label.onchange = remember;
    const descriptionField = node("label"),
      resultField = node("label");
    descriptionField.append(node("span", "field-label", "任务说明"), description);
    resultField.append(node("span", "field-label", "结果标注"), label);
    fields.append(descriptionField, resultField);
    expanded.append(fields);
    const actions = node("div", "sample-actions");
    function button(text, key, action, primary = false) {
      const b = node("button", "button " + (primary ? "primary" : "secondary"), text);
      b.disabled = busy;
      b.dataset.focusKey = key;
      b.onclick = () => recordingAction(action);
      return b;
    }
    const download = node("a", "button quiet", "下载样本 ZIP");
    download.hidden = true;
    actions.append(
      button(
        "保存标注",
        "save",
        async () => {
          await recordingRequest("/" + row.uid + "/annotation", "PUT", {
            label: label.value,
            description: description.value,
          });
          episodeDrafts.delete(row.uid);
        },
        true,
      ),
      button("重新检查", "inspect", () => recordingRequest("/" + row.uid + "/inspect", "POST")),
      button("原厂包导出", "native", async () => {
        const result = await recordingRequest("/" + row.uid + "/export", "POST");
        download.href = result.url;
        download.download = row.uid + ".zip";
        download.hidden = false;
        download.click();
      }),
      download,
    );
    expanded.append(actions);
    card.append(main, expanded);
    list.append(card);
  }
  if (focusUid && focusKey) {
    const target = list.querySelector(
      '[data-uid="' + CSS.escape(focusUid) + '"] [data-focus-key="' + CSS.escape(focusKey) + '"]',
    );
    if (target) target.focus({ preventScroll: true });
  }
}
async function refreshExportJobs() {
  const data = await recordingRequest("/exports"),
    signature = JSON.stringify(data.jobs);
  lastExports = data.jobs;
  const existing = new Set(data.jobs.map((r) => r.delete_id));
  for (const id of selectedExports) if (!existing.has(id)) selectedExports.delete(id);
  updateExportSelection();
  el("exportNavCount").textContent = data.jobs.length;
  if (signature === jobsSignature) return;
  jobsSignature = signature;
  const labels = {
    queued: "排队中",
    starting: "启动导出环境",
    preparing: "读取数据与初始化",
    converting: "对齐与并行编码",
    encoding: "编码视频",
    finalizing: "统计与视频收尾",
    validating: "官方加载校验",
    packing: "打包中",
    complete: "导出完成",
    failed: "导出失败",
  };
  const list = el("exportJobs");
  list.replaceChildren();
  if (!data.jobs.length) {
    const empty = node("div", "empty-state");
    empty.append(
      node("div", "empty-icon", "↗"),
      node("h3", "", "还没有导出任务"),
      node("p", "", "到采集样本中选择数据，创建你的第一个导出。"),
    );
    list.append(empty);
    return;
  }
  exportPage = Math.min(exportPage, Math.max(0, Math.ceil(data.jobs.length / pageSize) - 1));
  visibleExports = data.jobs.slice(exportPage * pageSize, (exportPage + 1) * pageSize);
  pagination("exportPagination", exportPage, data.jobs.length, (p) => {
    exportPage = p;
    jobsSignature = "";
    refreshExportJobs().catch((e) => showNotice(e.message, true));
  });
  for (const job of visibleExports) {
    const card = node("article", "job-card"),
      top = node("div", "job-top"),
      identity = node("div");
    identity.append(
      node("h3", "job-title", job.name),
      node(
        "div",
        "job-meta",
        (job.kind === "native" ? "原厂 ZIP" : "LeRobot v3.0") +
          " · " +
          (job.episodes || job.uids?.length || 0) +
          " 条样本" +
          (Number.isFinite(job.frames) ? " · " + job.frames + " 帧" : "") +
          (Number.isFinite(job.elapsed_s) ? " · 已耗时 " + job.elapsed_s.toFixed(1) + " 秒" : ""),
      ),
    );
    const pick = node("input");
    pick.type = "checkbox";
    pick.checked = selectedExports.has(job.delete_id);
    pick.disabled = !job.deletable;
    pick.setAttribute("aria-label", "选择导出 " + job.name);
    pick.onchange = () => {
      pick.checked ? selectedExports.add(job.delete_id) : selectedExports.delete(job.delete_id);
      updateExportSelection();
    };
    identity.prepend(pick);
    const actions = node("div", "job-actions");
    actions.append(
      badge(
        labels[job.state] || job.state,
        job.state === "complete" ? "good" : job.state === "failed" ? "bad" : "warn",
      ),
    );
    if (job.state === "complete") {
      const b = node("button", "button primary", "下载 ZIP ↓");
      b.setAttribute("aria-label", job.kind === "native" ? "下载原厂 ZIP" : "下载 LeRobot ZIP");
      b.onclick = () =>
        recordingAction(async () => {
          const result = await recordingRequest(
            job.kind === "native"
              ? "/exports/native/" + job.id + "/download"
              : "/lerobot/" + job.id + "/download",
            "POST",
          );
          const a = node("a");
          a.href = result.url;
          a.download = job.name + ".zip";
          document.body.append(a);
          a.click();
          a.remove();
        });
      actions.append(b);
    }
    if (job.state === "failed" && job.kind === "lerobot") {
      const retry = node("button", "button secondary", "重试");
      retry.onclick = () =>
        recordingAction(async () => {
          await recordingRequest("/lerobot", "POST", { name: job.name, uids: job.uids });
          jobsSignature = "";
          return "已重新排队，将复用已完成的样本转换";
        });
      actions.append(retry);
    }
    const remove = node("button", "button danger", "删除");
    remove.disabled = !job.deletable;
    remove.setAttribute("aria-label", "删除导出 " + job.name);
    remove.onclick = () => requestDelete("exports", [job.delete_id]);
    actions.append(remove);
    if (Number.isFinite(job.cache_hits))
      identity.append(node("div", "job-meta", "复用 " + job.cache_hits + " 条已转换样本"));
    if (Number.isFinite(job.remaining_conversion_s) && job.remaining_conversion_s > 0)
      identity.append(
        node(
          "div",
          "job-meta",
          "预计剩余转换 " + Math.ceil(job.remaining_conversion_s) + " 秒（不含校验与打包）",
        ),
      );
    top.append(identity, actions);
    card.append(top);
    if (!["complete", "failed"].includes(job.state)) {
      const progress = node("progress", "job-progress");
      progress.setAttribute("aria-label", "当前样本导出进度");
      if (Number.isFinite(job.overall_fraction)) {
        progress.max = 1;
        progress.value = job.overall_fraction;
        progress.setAttribute("aria-label", "全部样本转换进度");
      } else if (Number.isFinite(job.frame) && job.frames) {
        progress.max = job.frames;
        progress.value = job.frame;
      }
      card.append(progress);
      if (job.episode)
        card.append(
          node(
            "p",
            "job-meta",
            "样本 " +
              job.episode +
              "/" +
              job.episodes +
              (Number.isFinite(job.frame) ? " · 当前 " + job.frame + "/" + job.frames + " 帧" : ""),
          ),
        );
    }
    if (job.error) card.append(node("p", "warning-note", job.error));
    if (job.hardware_fallbacks?.length)
      card.append(
        node(
          "p",
          "warning-note",
          "本次硬件视频处理未成功，已自动使用 CPU 完成；具体原因保存在导出报告中。",
        ),
      );
    const detail = node("details", "job-detail");
    detail.open = openJobs.has(job.id);
    detail.ontoggle = () => (detail.open ? openJobs.add(job.id) : openJobs.delete(job.id));
    detail.append(node("summary", "", "处理详情"));
    const timings = node("div", "timing-list");
    for (const [key, value] of Object.entries(job.stage_seconds || {})) {
      if (key === "complete") continue;
      const item = node("div", "timing-item", labels[key] || key);
      item.append(node("b", "", Number(value).toFixed(1) + " 秒"));
      timings.append(item);
    }
    for (const [key, v] of Object.entries(job.cameras || {})) {
      const title =
        { head: "头部", left_wrist: "左腕", right_wrist: "右腕" }[key.split(".").at(-1)] || key;
      const item = node(
        "div",
        "timing-item",
        title + " · " + v.encoded + "/" + v.submitted + " 帧",
      );
      if (Number.isFinite(v.encode_seconds))
        item.append(
          node(
            "b",
            "",
            "编码 " +
              v.encode_seconds.toFixed(1) +
              "s / 统计 " +
              Number(v.statistics_seconds || 0).toFixed(1) +
              "s",
          ),
        );
      timings.append(item);
    }
    detail.append(node("div", "sample-id", "任务 " + job.id), timings);
    card.append(detail);
    list.append(card);
  }
}
async function exportSelected() {
  const uids = [...selectedEpisodes];
  if (!uids.length) throw Error("请先勾选样本");
  for (const uid of uids) {
    const draft = episodeDrafts.get(uid);
    if (draft) {
      await recordingRequest("/" + uid + "/annotation", "PUT", draft);
      episodeDrafts.delete(uid);
    }
  }
  if (el("exportFormat").value === "lerobot") {
    const result = await recordingRequest("/lerobot", "POST", {
      name: el("datasetName").value,
      uids,
    });
    el("exportDialog").close();
    switchView("exports");
    jobsSignature = "";
    await refreshExportJobs();
    return result.reused ? "已复用相同导出任务，无需重复转换" : "已加入导出队列";
  } else {
    if (uids.length !== 1) throw Error("原厂包一次导出一条；多条合并请选择 LeRobot");
    const result = await recordingRequest("/" + uids[0] + "/export", "POST");
    const link = node("a");
    link.href = result.url;
    link.download = uids[0] + ".zip";
    document.body.append(link);
    link.click();
    link.remove();
    el("exportDialog").close();
  }
}
function updateConnectionSummary() {
  const good = authenticated && el("receiver").dataset.state === "good";
  const ready =
    good && ["controller", "bridge", "scene"].every((id) => el(id).dataset.state === "good");
  el("connectionSummary").textContent = ready ? "已连接" : good ? "待检查" : "待连接";
  el("connectionSummary").dataset.state = ready ? "good" : "warn";
  el("connectionMini").dataset.state = good ? "good" : "bad";
  el("connectionMiniText").textContent = good ? "G01 已连接" : "等待连接 G01";
}

function statusRow(id, text, state = "waiting", detail = "") {
  const cell = el(id),
    value = document.createElement("span");
  value.className = "value";
  value.textContent = text;
  cell.replaceChildren(value);
  cell.dataset.state = state;
  if (detail) {
    const extra = document.createElement("span");
    extra.className = "details";
    extra.textContent = detail;
    cell.append(extra);
  }
}

function entryState() {
  el("enter").disabled = starting || !!vr || !authenticated || !teleopAvailable || !passthrough;
  updateConnectionSummary();
}

function feedbackRow(id, data, suffix, checkedAgo) {
  const values = ["left", "right"].map((side) => data["/hal/" + side + "_" + suffix]);
  const received = values.map((value) => value?.state === "received");
  const ages = values
    .filter((value) => value?.state === "received")
    .map((value) => value.age_ms + checkedAgo);
  const all = received.every(Boolean),
    any = received.some(Boolean);
  const latest = ages.length ? Math.max(...ages) : null;
  const state = all && latest >= 0 && latest < 1000 ? "good" : "warn";
  let detail =
    "左 " + (received[0] ? "已收到" : "等待") + " · 右 " + (received[1] ? "已收到" : "等待");
  if (latest !== null)
    detail += " · " + (latest < 0 ? "时间源待核对" : Math.round(latest) + " ms 前");
  statusRow(id, all ? "已收到反馈" : any ? "部分反馈已收到" : "等待反馈", state, detail);
}

async function detectPassthrough() {
  try {
    passthrough = !!(
      isSecureContext &&
      navigator.xr &&
      (await navigator.xr.isSessionSupported("immersive-ar"))
    );
    statusRow(
      "passthrough",
      passthrough ? "支持透视" : "透视不可用",
      passthrough ? "good" : "warn",
    );
    if (!passthrough) el("message").textContent = "请在支持透视的 Quest Browser 中打开此页面。";
  } catch {
    passthrough = false;
    statusRow("passthrough", "检测失败", "warn");
  }
  entryState();
}

export async function refreshStatus() {
  if (polling || vr || starting) return;
  polling = true;
  try {
    if (!key) {
      authenticated = false;
      teleopAvailable = false;
      statusRow("receiver", "等待配对", "warn");
      statusRow("authentication", "缺少配对信息", "bad");
      el("message").textContent = "请从 Quest G01 遥操应用连接。";
      return;
    }
    const response = await fetch("/api/ui/status", {
      cache: "no-store",
      headers: { Authorization: "Bearer " + key },
      signal: AbortSignal.timeout(2500),
    });
    if (response.status === 403) {
      authenticated = false;
      teleopAvailable = false;
      statusRow("receiver", "已连接", "good");
      statusRow("authentication", "认证失败", "bad");
      for (const id of ["scene", "controller", "bridge", "arms", "grippers"])
        statusRow(id, "等待认证", "waiting");
      el("message").textContent = "配对信息不匹配，请从已配对应用重新连接。";
      return;
    }
    if (!response.ok) throw Error("status_http");
    const data = await response.json();
    authenticated = data.authenticated === true;
    teleopAvailable = data.teleop_available === true && data.ready_for_teleop === true;
    statusRow("receiver", "已连接", "good");
    statusRow(
      "authentication",
      authenticated ? "已通过" : "未通过",
      authenticated ? "good" : "bad",
    );
    statusRow(
      "scene",
      data.scene === "copilot" ? "Copilot" : data.scene || "未读取",
      data.scene === "copilot" ? "good" : "warn",
    );
    const controllers = {
      running: "运行中",
      exited: "已退出",
      disabled: "实体入口未启用",
      unknown: "尚未确认",
    };
    statusRow(
      "controller",
      controllers[data.controller] || "尚未确认",
      data.controller === "running" ? "good" : "warn",
    );
    statusRow(
      "bridge",
      data.bridge?.state === "connected" ? "已连接" : "暂不可用",
      data.bridge?.state === "connected" ? "good" : "warn",
    );
    feedbackRow("arms", data.feedback || {}, "arm_data", data.checked_ms_ago || 0);
    feedbackRow("grippers", data.feedback || {}, "ee_data", data.checked_ms_ago || 0);
    el("lastChecked").textContent = "最近检查 " + new Date().toLocaleTimeString("zh-CN");
    el("message").textContent = data.session_active
      ? "机器人已有遥操会话，请等待该会话结束。"
      : !data.teleop_available
        ? "G01 接收器当前仅提供输入检查，请启用实体入口。"
        : !passthrough
          ? "此浏览器暂不可用透视，请在 Quest Browser 中重试。"
          : data.controller !== "running"
            ? "请确认原厂控制程序的运行状态。"
            : !data.ready_for_teleop
              ? data.readiness_message || "等待机器人状态与反馈就绪。"
              : "面向工作区，准备好后进入透视。";
    await refreshRecordings();
  } catch {
    authenticated = false;
    teleopAvailable = false;
    statusRow("receiver", "连接中断", "bad");
    statusRow("authentication", "待重新确认", "waiting");
    for (const id of ["scene", "controller", "bridge", "arms", "grippers"])
      statusRow(id, "等待连接", "waiting");
    el("message").textContent = "请检查机器人接收服务和无线连接，页面会自动重试。";
  } finally {
    polling = false;
    entryState();
  }
}

function dataRows(result) {
  const rows = result?.vr_data?.vr_controller_states;
  return Array.isArray(rows) &&
    rows.length === 3 &&
    ["left", "right", "head"].every((side, i) => rows[i].name === side)
    ? rows
    : null;
}

function notePress(next, prior) {
  const a = dataRows(next),
    b = dataRows(prior);
  if (!a) return;
  const labels = [
      ["左 X", "左 Y", "左摇杆"],
      ["右 A", "右 B", "右摇杆"],
    ],
    pressed = [];
  for (let i = 0; i < 2; i++)
    ["key_one", "key_two", "axis_click"].forEach((name, j) => {
      if (a[i][name] && !b?.[i]?.[name]) pressed.push(labels[i][j]);
    });
  if (pressed.length) lastPress = pressed.join(" + ");
}

function poseFields(pose) {
  if (!pose) return null;
  const p = pose.transform.position,
    q = pose.transform.orientation;
  return { p: [p.x, p.y, p.z], q: [q.x, q.y, q.z, q.w], emulated: pose.emulatedPosition };
}

function handFields(frame, side) {
  const src = [...vr.inputSources].find(
    (s) => s.handedness === side && s.gripSpace && s.gamepad?.mapping === "xr-standard",
  );
  if (!src) return null;
  const pose = poseFields(frame.getPose(src.gripSpace, reference)),
    buttons = Array.from(src.gamepad.buttons, (b) => b.value);
  const touch =
    !src.hand &&
    Array.from(src.profiles).some(
      (p) => p.startsWith("oculus-touch") || p.startsWith("meta-quest-touch-"),
    );
  return {
    ...pose,
    tracked: !!pose && !pose.emulated && touch && buttons.length >= 2,
    buttons,
    axes: Array.from(src.gamepad.axes),
    trigger: buttons[0],
    squeeze: buttons[1],
  };
}

function pointerFields(frame) {
  const src = [...vr.inputSources].find((s) => s.handedness === "left" && s.targetRaySpace);
  return src ? poseFields(frame.getPose(src.targetRaySpace, reference)) : null;
}

function idle(reason) {
  if (ws?.readyState === WebSocket.OPEN && ticket)
    ws.send(JSON.stringify({ op: "idle", ticket, reason }));
}

function connectControl() {
  if (!vr || document.hidden || vr.visibilityState !== "visible" || ws) return;
  clearTimeout(reconnectTimer);
  ticket = "";
  const query = "?key=" + encodeURIComponent(key) + "&stream=1&mode=factory-vr";
  const socket = new WebSocket(
    (location.protocol === "https:" ? "wss" : "ws") +
      "://" +
      location.host +
      "/xr-factory-vr" +
      query,
  );
  ws = socket;
  socket.onmessage = (e) => {
    if (ws !== socket) return;
    const result = JSON.parse(e.data);
    if (result.mode !== "factory_vr_drive" || result.preview !== false) {
      el("message").textContent = "入口模式不匹配";
      vr?.end();
      return;
    }
    notePress(result, reply);
    ticket = result.ticket;
    reply = result;
    lastAck = performance.now();
    el("message").textContent = result.state || "G01 已连接";
  };
  socket.onerror = () => {
    el("message").textContent = "遥操输入连接中断，正在重连；采集任务保留在 G01";
  };
  socket.onclose = () => {
    if (ws !== socket) return;
    ws = null;
    ticket = "";
    el("message").textContent = "等待恢复遥操输入；重新连接后会核对原采集任务";
    if (vr) reconnectTimer = setTimeout(connectControl, 1500);
  };
}

export function frame(t, xr) {
  if (!vr) return;
  vr.requestAnimationFrame(frame);
  const viewer = xr.getViewerPose(reference),
    left = handFields(xr, "left"),
    hand = handFields(xr, "right");
  const pointer = pointerFields(xr);
  view.panel.update(poseFields(viewer), left, pointer);
  gl.bindFramebuffer(gl.FRAMEBUFFER, layer.framebuffer);
  gl.disable(gl.SCISSOR_TEST);
  gl.clearColor(0.04, 0.07, 0.1, vr.environmentBlendMode === "alpha-blend" ? 0 : 1);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  if (viewer)
    for (const eye of viewer.views)
      view.draw(
        eye,
        viewer,
        layer.getViewport(eye),
        [left, hand],
        pointer,
        t,
        reply,
        lastAck,
        lastPress,
      );
  // Keep the original sample fields and transport cadence. Panel interaction only reads them.
  if (
    ws?.readyState !== WebSocket.OPEN ||
    !ticket ||
    vr.visibilityState !== "visible" ||
    ws.bufferedAmount > 0
  )
    return;
  ws.send(
    JSON.stringify({
      op: "sample",
      ticket,
      seq: ++seq,
      xr_ms: t,
      sent_ms: performance.now(),
      origin_ms: performance.timeOrigin,
      pTracked: !!viewer && !viewer.emulatedPosition,
      tracked: !!hand?.tracked,
      head: poseFields(viewer),
      left,
      hand,
    }),
  );
}

export async function begin() {
  if (vr || starting) return;
  starting = true;
  entryState();
  try {
    if (!navigator.xr || !isSecureContext) throw Error("需要 Quest Browser 的 WebXR");
    // Request XR directly from the click so the browser retains user activation.
    vr = await navigator.xr.requestSession("immersive-ar", { requiredFeatures: ["local-floor"] });
    try {
      await recordingRequest("/settings", "PUT", {
        description: el("taskDescription").value.trim() || "Quest 遥操采集",
      });
    } catch (error) {
      el("recordingMessage").textContent = "任务说明未保存：" + error.message;
    }
    if (vr.environmentBlendMode !== "alpha-blend")
      throw Error("透视未开启，请检查头显权限和浏览器支持");
    ticket = "";
    reply = null;
    seq = 0;
    lastAck = 0;
    lastPress = "";
    clearInterval(pollTimer);
    vr.addEventListener("end", () => {
      idle("session_ended");
      clearTimeout(reconnectTimer);
      const socket = ws;
      ws = null;
      vr = null;
      ticket = "";
      socket?.close();
      view?.panel.cancel();
      view?.dispose();
      view = null;
      el("end").hidden = true;
      entryState();
      pollTimer = setInterval(refreshStatus, 2000);
      refreshStatus();
    });
    vr.addEventListener("visibilitychange", () => {
      if (vr?.visibilityState !== "visible") {
        view?.panel.cancel();
        idle("visibility");
      } else connectControl();
    });
    reference = await vr.requestReferenceSpace("local-floor");
    reference.addEventListener("reset", () => {
      view?.panel.cancel();
      idle("reference_reset");
      vr?.end();
    });
    gl = document
      .createElement("canvas")
      .getContext("webgl", { xrCompatible: true, alpha: true, premultipliedAlpha: true });
    if (!gl) throw Error("无法创建 WebGL");
    await gl.makeXRCompatible();
    layer = new XRWebGLLayer(vr, gl, { alpha: true });
    vr.updateRenderState({ baseLayer: layer });
    view = new SpatialView(gl);
    connectControl();
    el("end").hidden = false;
    vr.requestAnimationFrame(frame);
  } catch (error) {
    if (vr) {
      await vr.end();
      vr = null;
    }
    el("message").textContent = error.message;
  } finally {
    starting = false;
    entryState();
  }
}

el("enter").onclick = begin;
el("saveTask").onclick = () =>
  recordingAction(() =>
    recordingRequest("/settings", "PUT", { description: el("taskDescription").value }),
  );
el("exportSelected").onclick = () => recordingAction(exportSelected);
el("stopRecording").onclick = () => recordingAction(() => recordingRequest("/stop", "POST"));
el("reloadRecords").onclick = () => {
  recordsSignature = "";
  refreshRecordings();
};
el("end").onclick = () => vr?.end();
window.addEventListener("pagehide", () => {
  view?.panel.cancel();
  idle("pagehide");
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    view?.panel.cancel();
    idle("hidden");
  } else {
    connectControl();
    if (!vr) refreshStatus();
  }
});
detectPassthrough();
refreshStatus();
pollTimer = setInterval(refreshStatus, 2000);

// Presentation-only navigation. Control transport and XR lifecycle above are unchanged.
document
  .querySelectorAll("[data-view]")
  .forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));
document
  .querySelectorAll("[data-close-dialog]")
  .forEach((b) => (b.onclick = () => b.closest("dialog").close()));
el("openExport").onclick = () => {
  updateSelection();
  el("exportError").textContent = "";
  el("exportDialog").showModal();
};
el("clearSelection").onclick = () => {
  selectedEpisodes.clear();
  updateSelection();
  renderEpisodes();
};
el("sampleSearch").oninput = () => {
  samplePage = 0;
  renderEpisodes();
};
document.querySelectorAll("[data-filter]").forEach(
  (b) =>
    (b.onclick = () => {
      samplePage = 0;
      sampleFilter = b.dataset.filter;
      document
        .querySelectorAll("[data-filter]")
        .forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
      renderEpisodes();
    }),
);
el("exportFormat").onchange = () => {
  el("exportFormatHint").textContent =
    el("exportFormat").value === "lerobot"
      ? "30 FPS · 16 维动作与实测 · 头部及左右腕三路视频。多条样本合并为一个数据集。"
      : "保留原厂文件及 Quest 附加数据，一次导出一条样本。";
};
updateSelection();
renderEpisodes();

// Data management is independent of WebXR sampling and controls.
el("deleteSamples").onclick = () => requestDelete("samples", [...selectedEpisodes]);
el("deleteExports").onclick = () => requestDelete("exports", [...selectedExports]);
el("selectPage").onclick = () => {
  for (const r of visibleSamples)
    if (!["starting", "recording", "stopping", "processing"].includes(r.state))
      selectedEpisodes.add(r.uid);
  updateSelection();
  renderEpisodes();
};
el("selectExportPage").onclick = () => {
  for (const r of visibleExports) if (r.deletable) selectedExports.add(r.delete_id);
  jobsSignature = "";
  refreshExportJobs().catch((e) => showNotice(e.message, true));
};
el("clearExportSelection").onclick = () => {
  selectedExports.clear();
  jobsSignature = "";
  refreshExportJobs().catch((e) => showNotice(e.message, true));
};
el("confirmDelete").onclick = confirmDelete;
el("cancelDelete").onclick = () => el("deleteDialog").close();
el("deleteDialog").addEventListener("cancel", (e) => {
  if (el("cancelDelete").disabled) e.preventDefault();
});

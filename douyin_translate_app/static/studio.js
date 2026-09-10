(() => {
  "use strict";

  const state = { jobs: [], filter: "all", pollTimer: 0, delay: 2000 };
  const $ = (selector, root = document) => root.querySelector(selector);
  const list = $("#taskList");
  const message = $("#composerMessage");
  const start = $("#startWorkflow");
  const drawer = $("#jobDrawer");

  const labels = {
    smart: "智能处理",
    original: "保留原声",
    trending: "热点音乐",
    queued: "排队中",
    running: "处理中",
    ready: "待发布",
    failed: "需重试",
    cancelled: "已取消",
    interrupted: "已中断",
    completed: "已完成"
  };

  async function api(path, options = {}) {
    const response = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options
    });
    let body = {};
    try { body = await response.json(); } catch (_) { /* response may be empty */ }
    if (!response.ok) {
      const detail = body.detail;
      throw new Error(typeof detail === "string" ? detail : detail?.message || `请求失败：${response.status}`);
    }
    return body;
  }

  function selectedMode() {
    return $("input[name='workflowMode']:checked")?.value || "smart";
  }

  function rememberMode() {
    localStorage.setItem("lihu-workflow-mode", selectedMode());
  }

  function restoreMode() {
    const saved = localStorage.getItem("lihu-workflow-mode");
    const radio = saved && $(`input[name='workflowMode'][value='${saved}']`);
    if (radio) radio.checked = true;
  }

  function groupFor(job) {
    if (["queued", "running", "interrupted"].includes(job.status)) return "processing";
    if (job.status === "ready") return "ready";
    if (job.status === "completed") return "completed";
    return "all";
  }

  function updateCounts() {
    $("#countAll").textContent = state.jobs.length;
    $("#countProcessing").textContent = state.jobs.filter(j => groupFor(j) === "processing").length;
    $("#countReady").textContent = state.jobs.filter(j => groupFor(j) === "ready").length;
    $("#countCompleted").textContent = state.jobs.filter(j => groupFor(j) === "completed").length;
  }

  function taskTitle(job) {
    const result = job.result || {};
    if (result.caption) return result.caption.split(/\r?\n/)[0].slice(0, 80);
    return job.share_text.replace(/https?:\/\/\S+/g, "抖音视频").trim().slice(0, 80) || "抖音视频";
  }

  function makeButton(text, action) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.addEventListener("click", event => { event.stopPropagation(); action(); });
    return button;
  }

  function render() {
    updateCounts();
    const visible = state.jobs.filter(job => state.filter === "all" || groupFor(job) === state.filter);
    list.replaceChildren();
    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.innerHTML = "<span>◇</span><strong>这里暂时没有任务</strong><p>开始一个新任务，处理进度会自动更新。</p>";
      list.append(empty);
      return;
    }

    visible.forEach(job => {
      const row = $("#taskTemplate").content.firstElementChild.cloneNode(true);
      $(".task-title", row).textContent = taskTitle(job);
      const time = job.created_at ? new Date(job.created_at).toLocaleString("zh-CN", { hour12: false }) : "";
      $(".task-meta", row).textContent = `${labels[job.mode] || job.mode} · ${time}`;
      $(".task-progress i", row).style.width = `${Math.max(0, Math.min(100, Number(job.progress || 0)))}%`;
      $(".task-progress small", row).textContent = job.message || labels[job.stage] || "等待处理";
      const status = $(".task-status", row);
      status.textContent = labels[job.status] || job.status;
      status.classList.add(job.status);
      const actions = $(".task-actions", row);
      if (["failed", "cancelled", "interrupted"].includes(job.status)) {
        actions.append(makeButton("重新处理", () => retry(job.job_id)));
      }
      if (["queued", "running"].includes(job.status)) {
        actions.append(makeButton("取消", () => cancel(job.job_id)));
      }
      $(".task-main", row).addEventListener("click", () => openJob(job));
      list.append(row);
    });
  }

  function detailBlock(label, content) {
    const block = document.createElement("section");
    block.className = "detail-card";
    const heading = document.createElement("label");
    heading.textContent = label;
    const value = document.createElement("p");
    value.textContent = content || "—";
    block.append(heading, value);
    return block;
  }

  function openJob(job) {
    const result = job.result || {};
    $("#drawerTitle").textContent = taskTitle(job);
    const body = $("#drawerBody");
    body.replaceChildren(
      detailBlock("当前状态", `${labels[job.status] || job.status} · ${job.message || ""}`),
      detailBlock("英文发布文案", result.caption),
      detailBlock("处理方式", result.effective_mode === "dubbed" ? "英文配音 + 英文字幕" : labels[job.mode] || job.mode)
    );
    if (job.error) body.append(detailBlock("错误信息", job.error));
    if (result.music_recommendations?.length) {
      body.append(detailBlock("热点音乐建议", result.music_recommendations.map(song => `${song.title || ""} — ${song.artist || ""}`).join("\n")));
    }
    drawer.showModal();
  }

  async function createWorkflow() {
    const input = $("#shareText");
    const shareText = input.value.trim();
    if (!shareText) {
      message.className = "error";
      message.textContent = "请先粘贴抖音链接或分享文案。";
      input.focus();
      return;
    }
    start.disabled = true;
    message.className = "";
    message.textContent = "正在创建后台任务……";
    rememberMode();
    try {
      const response = await api("/api/workflows", {
        method: "POST",
        body: JSON.stringify({ share_text: shareText, mode: selectedMode() })
      });
      input.value = "";
      state.jobs.unshift(response.job);
      state.filter = "all";
      activateTab("all");
      render();
      schedulePoll(true);
      message.textContent = "任务已开始，可以关闭页面，稍后再回来查看。";
    } catch (error) {
      message.className = "error";
      message.textContent = error.message;
    } finally {
      start.disabled = false;
    }
  }

  async function retry(jobId) {
    try {
      const response = await api(`/api/workflows/${encodeURIComponent(jobId)}/retry`, { method: "POST" });
      replaceJob(response.job);
      schedulePoll(true);
    } catch (error) { message.textContent = error.message; message.className = "error"; }
  }

  async function cancel(jobId) {
    try {
      const response = await api(`/api/workflows/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
      replaceJob(response.job);
    } catch (error) { message.textContent = error.message; message.className = "error"; }
  }

  function replaceJob(job) {
    const index = state.jobs.findIndex(value => value.job_id === job.job_id);
    if (index >= 0) state.jobs[index] = job; else state.jobs.unshift(job);
    render();
  }

  async function loadJobs() {
    const response = await api("/api/workflows");
    state.jobs = response.jobs || [];
    render();
  }

  function hasActiveJobs() {
    return state.jobs.some(job => ["queued", "running"].includes(job.status));
  }

  function schedulePoll(immediate = false) {
    clearTimeout(state.pollTimer);
    if (!hasActiveJobs()) { state.delay = 2000; return; }
    state.pollTimer = window.setTimeout(async () => {
      try {
        await loadJobs();
        state.delay = 2000;
      } catch (_) {
        state.delay = Math.min(8000, state.delay * 2);
      }
      schedulePoll();
    }, immediate ? 50 : state.delay);
  }

  function activateTab(filter) {
    document.querySelectorAll(".tab").forEach(tab => tab.classList.toggle("active", tab.dataset.filter === filter));
  }

  document.querySelectorAll("input[name='workflowMode']").forEach(input => input.addEventListener("change", rememberMode));
  document.querySelectorAll(".tab").forEach(tab => tab.addEventListener("click", () => {
    state.filter = tab.dataset.filter;
    activateTab(state.filter);
    render();
  }));
  start.addEventListener("click", createWorkflow);
  $("#shareText").addEventListener("keydown", event => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") createWorkflow();
  });
  $("#refreshJobs").addEventListener("click", () => loadJobs().then(() => schedulePoll(true)).catch(error => { message.textContent = error.message; }));
  $("#closeDrawer").addEventListener("click", () => drawer.close());
  drawer.addEventListener("click", event => { if (event.target === drawer) drawer.close(); });
  window.addEventListener("pagehide", () => clearTimeout(state.pollTimer));

  restoreMode();
  loadJobs().then(schedulePoll).catch(error => {
    message.className = "error";
    message.textContent = error.message;
  });
})();

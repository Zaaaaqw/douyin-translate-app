(() => {
  "use strict";

  const state = { jobs: [], filter: "all", pollTimer: 0, delay: 2000, selectionMode: false, selected: new Set() };
  const $ = (selector, root = document) => root.querySelector(selector);
  const list = $("#taskList");
  const message = $("#composerMessage");
  const start = $("#startWorkflow");
  const drawer = $("#jobDrawer");
  const batchDelete = $("#batchDelete");
  const batchDeleteBar = $("#batchDeleteBar");
  const selectedCount = $("#selectedCount");
  const confirmBatchDelete = $("#confirmBatchDelete");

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
    if (job.published_manually && ["ready", "completed"].includes(job.status)) return "completed";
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

  function isGallery(job) {
    return job.result?.media_kind === "gallery";
  }

  function makeButton(text, action) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.addEventListener("click", event => { event.stopPropagation(); action(); });
    return button;
  }

  function canDelete(job) {
    if (["queued", "running"].includes(job.status)) return false;
    return !job.publish_status || ["FAILED", "PUBLISH_COMPLETE", "SUCCESS"].includes(job.publish_status);
  }

  function visibleJobs() {
    return state.jobs.filter(job => state.filter === "all" || groupFor(job) === state.filter);
  }

  function updateBatchBar() {
    if (!batchDeleteBar) return;
    batchDeleteBar.hidden = !state.selectionMode;
    batchDelete.hidden = state.selectionMode;
    selectedCount.textContent = `已选 ${state.selected.size} 项`;
    confirmBatchDelete.disabled = state.selected.size===0;
  }

  function render() {
    updateCounts();
    const known = new Set(state.jobs.map(job=>job.job_id));
    for (const jobId of state.selected) if (!known.has(jobId)) state.selected.delete(jobId);
    const visible = visibleJobs();
    list.replaceChildren();
    if (!visible.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.innerHTML = "<strong>这里暂时没有任务</strong><p>在导入作品中粘贴链接，处理进度会自动更新。</p>";
      list.append(empty);
      updateBatchBar();
      return;
    }

    visible.forEach(job => {
      const row = $("#taskTemplate").content.firstElementChild.cloneNode(true);
      let selector = null;
      if (state.selectionMode) {
        row.classList.add("selecting");
        const label = document.createElement("label");
        label.className = "task-select";
        selector = document.createElement("input");
        selector.type = "checkbox";
        selector.checked = state.selected.has(job.job_id);
        selector.disabled = !canDelete(job);
        selector.setAttribute("aria-label", `选择 ${taskTitle(job)}`);
        selector.addEventListener("change",()=>{
          if (selector.checked) state.selected.add(job.job_id); else state.selected.delete(job.job_id);
          row.classList.toggle("selected",selector.checked);
          updateBatchBar();
        });
        label.append(selector);
        row.prepend(label);
        row.classList.toggle("selected",selector.checked);
      }
      $(".task-title", row).textContent = taskTitle(job);
      const time = job.created_at ? new Date(job.created_at).toLocaleString("zh-CN", { hour12: false }) : "";
      $(".task-meta", row).textContent = `${labels[job.mode] || job.mode}，${time}`;
      if (isGallery(job)) {
        $(".task-meta", row).textContent = `图集（${job.result.image_count} 张），${time}`;
        $(".task-thumb", row).textContent = "图集";
      }
      $(".task-progress i", row).style.width = `${Math.max(0, Math.min(100, Number(job.progress || 0)))}%`;
      $(".task-progress small", row).textContent = job.message || labels[job.stage] || "等待处理";
      const status = $(".task-status", row);
      const pendingPublish = ["QUEUED", "SUBMITTING", "PROCESSING_UPLOAD", "PROCESSING_DOWNLOAD", "SEND_TO_USER_INBOX"].includes(job.publish_status);
      const manualCompleted = job.published_manually && ["ready", "completed"].includes(job.status);
      status.textContent = job.published_via_api ? "已发布（TikTok API）"
        : manualCompleted ? "已发布（手动标记）"
        : pendingPublish ? "TikTok 发布处理中"
        : job.publish_status === "FAILED" ? "TikTok 发布失败，可重试"
        : labels[job.status] || job.status;
      if (isGallery(job) && job.status === "completed" && !job.publish_status) status.textContent = "图集已保存";
      if (job.publish_status === "UNKNOWN") status.textContent = "发布结果待确认";
      status.classList.add(job.published_via_api || manualCompleted ? "completed" : job.publish_status === "FAILED" ? "failed" : job.status);
      if (job.publish_fail_reason) status.title = job.publish_fail_reason;
      const actions = $(".task-actions", row);
      if (!state.selectionMode) {
        if (["failed", "cancelled", "interrupted"].includes(job.status)) {
          actions.append(makeButton("重新处理", () => retry(job.job_id)));
        }
        if (["queued", "running"].includes(job.status)) {
          actions.append(makeButton("取消", () => cancel(job.job_id)));
        }
        addVideoActions(job, actions);
      } else actions.remove();
      $(".task-main", row).addEventListener("click", () => {
        if (state.selectionMode) { if (selector && !selector.disabled) selector.click(); }
        else openJob(job);
      });
      list.append(row);
    });
    updateBatchBar();
  }

  function addVideoActions(job, actions) {
    if (["queued", "running"].includes(job.status)) return;
    if (isGallery(job) && job.status === "completed") {
      actions.append(makeButton("查看图集", () => openJob(job)));
      const download = document.createElement("a");
      download.href = `/api/workflows/${encodeURIComponent(job.job_id)}/gallery.zip`;
      download.textContent = "下载整组";
      actions.append(download);
    }
    if (!isGallery(job) && (job.video_id || job.result?.video_id) && !job.published_via_api && (["ready", "completed"].includes(job.status) || job.published_manually)) {
      const mark = makeButton(job.published_manually ? "取消已发布标记" : "标记已发布", () => markPublished(job, mark));
      mark.className = "mark-published";
      mark.setAttribute("aria-pressed", String(Boolean(job.published_manually)));
      mark.title = "仅记录本地状态，不修改 TikTok 发布结果";
      actions.append(mark);
    }
    const remove = makeButton(isGallery(job) ? "删除图集" : "删除视频", () => deleteVideo(job, remove));
    remove.className = "delete-video";
    actions.append(remove);
  }

  async function markPublished(job, button) {
    button.disabled = true;
    try {
      const response = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/status`, {
        method: "PUT", body: JSON.stringify({status:job.published_manually ? "auto" : "published"})
      });
      replaceJob(response.job);
      if (drawer.open) openJob(response.job);
      message.textContent = response.job.published_manually ? "已标记为已发布（本地记录）" : "已取消已发布标记";
    } catch(error) { message.textContent = error.message; message.className = "error"; }
    finally { button.disabled = false; }
  }

  async function deleteVideo(job, button) {
    const warning = isGallery(job)
      ? "本地图集、动态片段和相关任务记录将被删除；抖音原作品保持不变。此操作不可撤销。"
      : "原视频、英文成片、字幕、翻译和相关任务记录将从本地删除；TikTok 上已发布的视频保持不变。此操作不可撤销。";
    if (!window.confirm(`确定删除“${taskTitle(job)}”吗？${warning}`)) return;
    button.disabled = true;
    try {
      const response = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/video`, {method:"DELETE"});
      const removed = new Set(response.deleted_job_ids || [job.job_id]);
      state.jobs = state.jobs.filter(value => !removed.has(value.job_id));
      drawer.close();
      render();
      message.textContent = response.message || "本地视频已删除";
    } catch(error) { message.textContent = error.message; message.className = "error"; }
    finally { button.disabled = false; }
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

  function checkboxControl(labelText, checked = false) {
    const label = document.createElement("label");
    label.className = "publish-check";
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = checked;
    const text = document.createElement("span");
    text.textContent = labelText;
    label.append(input, text);
    return { label, input };
  }

  function privacyLabel(value) {
    return {
      PUBLIC_TO_EVERYONE: "所有人可见",
      MUTUAL_FOLLOW_FRIENDS: "互相关注好友",
      FOLLOWER_OF_CREATOR: "关注者可见",
      SELF_ONLY: "仅自己可见"
    }[value] || value;
  }

  function publishControls(job, packageValue, creatorState = {}) {
    const panel = document.createElement("section");
    panel.className = "publish-panel";
    const heading = document.createElement("h3");
    heading.textContent = "发布到 TikTok";
    const preview = document.createElement("video");
    preview.controls = true;
    preview.preload = "metadata";
    preview.src = packageValue.media_url;
    const caption = document.createElement("textarea");
    caption.rows = 5;
    caption.id = "videoPublishCaption";
    caption.value = packageValue.caption || "";
    caption.setAttribute("aria-label", "TikTok 英文发布文案");
    const captionLabel = document.createElement("label");
    captionLabel.htmlFor = caption.id;
    captionLabel.textContent = "英文发布文案";

    const music = packageValue.music_recommendations?.[0] || {};
    const musicNote = document.createElement("p");
    musicNote.className = "publish-music";
    musicNote.textContent = music.title
      ? `热点音乐建议：${music.title}${music.artist ? ` — ${music.artist}` : ""}（请使用 Studio 路径添加）`
      : "API 直发将保留当前视频声音";

    const settings = document.createElement("details");
    settings.className = "direct-settings";
    const summary = document.createElement("summary");
    summary.textContent = "API 直发设置";
    const creator = creatorState.creator || null;
    const privacy = document.createElement("select");
    privacy.setAttribute("aria-label", "TikTok 隐私范围");
    const privacyPlaceholder = document.createElement("option");
    privacyPlaceholder.value = "";
    privacyPlaceholder.textContent = "请选择可见范围";
    privacy.append(privacyPlaceholder);
    const privacyField = document.createElement("label");
    privacyField.textContent = "可见范围";
    privacyField.append(privacy);
    const privacyOptions = creator?.privacy_level_options || [];
    privacyOptions.forEach(value => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = privacyLabel(value);
      privacy.append(option);
    });
    const comment = checkboxControl("允许评论", creator ? !creator.comment_disabled : false);
    comment.input.disabled = Boolean(creator?.comment_disabled);
    const confirm = checkboxControl("我确认拥有内容发布权，并同意立即发布及音乐使用声明");
    const connection = document.createElement("p");
    connection.className = "publish-connection";
    if (creator) {
      connection.textContent = `已连接：${creator.creator_nickname || creator.display_name || "TikTok 账号"}`;
    } else {
      connection.textContent = creatorState.error || "TikTok API 授权待连接";
      const reconnect = document.createElement("a");
      reconnect.href = "/api/tiktok/oauth/start";
      reconnect.textContent = "连接 TikTok";
      connection.append("；", reconnect);
    }
    settings.append(summary, comment.label);
    const required = document.createElement("div");
    required.className = "publish-required";
    required.append(connection, privacyField, confirm.label);

    const actions = document.createElement("div");
    actions.className = "publish-actions";
    const tools = document.createElement("div");
    tools.className = "publish-tools";
    const direct = makeButton(
      "API 直发",
      () => directPublish(job, packageValue, caption.value, privacy, comment.input, confirm.input, direct)
    );
    direct.className = "publish-primary";
    direct.disabled = !creator || !privacyOptions.length;
    const studio = makeButton(
      window.matchMedia("(max-width: 760px)").matches ? "手机 TikTok 发布" : "Studio 添加音乐",
      () => handoff(job, packageValue, caption.value, studio)
    );
    const download = document.createElement("a");
    download.href = packageValue.media_url;
    download.download = packageValue.download_filename;
    download.textContent = "下载视频";
    const copy = makeButton("复制文案", async () => {
      await navigator.clipboard.writeText(caption.value);
      copy.textContent = "已复制";
    });
    actions.append(direct, studio);
    tools.append(download, copy);
    const result = document.createElement("p");
    result.className = "publish-result";
    panel.append(heading, preview, captionLabel, caption, musicNote, required, settings, tools, actions, result);
    return panel;
  }

  async function waitForDirectPublish(job, result, draftMode = false) {
    for (let attempt = 0; attempt < 90; attempt += 1) {
      await new Promise(resolve => window.setTimeout(resolve, 2000));
      const response = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/publish-status`);
      const publishJob = response.job || {};
      const status = String(publishJob.status || "").toUpperCase();
      if (status === "FAILED") throw new Error(publishJob.fail_reason || "TikTok 发布失败");
      if (status === "UNKNOWN") throw new Error(publishJob.fail_reason || "发布结果待确认，请先在 TikTok 查看作品");
      if (status === "SEND_TO_USER_INBOX") {
        result.textContent = "图集已送达 TikTok 草稿。请打开手机 TikTok 收件箱，选择热歌并完成发布。";
        await loadJobs();
        return;
      }
      if (["PUBLISH_COMPLETE", "SUCCESS"].includes(status)) {
        result.textContent = "TikTok 已发布完成。";
        await loadJobs();
        return;
      }
      const uploaded = Number(publishJob.uploaded_bytes || 0);
      const total = Number(publishJob.total_bytes || 0);
      const percent = total ? Math.min(100, Math.round(uploaded * 100 / total)) : 0;
      result.textContent = status === "QUEUED"
        ? (draftMode ? "TikTok 草稿上传已排队，可关闭页面。" : "API 直发已排队，可关闭页面。")
        : `TikTok 正在处理${percent ? ` · 上传 ${percent}%` : ""}……`;
    }
    result.textContent = "素材已提交 TikTok，平台仍在处理，可稍后回来查看。";
  }

  async function directPublish(job, packageValue, caption, privacy, comment, confirm, button) {
    const result = $(".publish-result", button.closest(".publish-panel"));
    if (!privacy.value) {
      result.textContent = "请选择可见范围。";
      privacy.focus();
      return;
    }
    if (!confirm.checked) {
      result.textContent = "请先勾选一次发布确认。";
      confirm.focus();
      return;
    }
    button.disabled = true;
    result.textContent = "正在创建 API 直发任务……";
    try {
      const response = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/publish`, {
        method: "POST",
        body: JSON.stringify({
          title: caption,
          privacy_level: privacy.value,
          allow_comment: comment.checked,
          allow_duet: false,
          allow_stitch: false,
          brand_content_toggle: false,
          brand_organic_toggle: false,
          commercial_disclosure: false,
          is_aigc: packageValue.media_kind === "dubbed",
          bgm_mode: "none",
          ownership_confirmed: confirm.checked,
          publish_consent: confirm.checked,
          music_usage_confirmed: confirm.checked,
          branded_content_policy_confirmed: false
        })
      });
      result.textContent = response.message || "API 直发已进入后台队列。";
      await waitForDirectPublish(job, result);
    } catch (error) {
      result.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  async function shareOnMobile(packageValue, caption, result) {
    const response = await fetch(packageValue.media_url, { credentials: "same-origin" });
    if (!response.ok) throw new Error(`视频下载失败：${response.status}`);
    const blob = await response.blob();
    const file = new File([blob], packageValue.download_filename, { type: blob.type || "video/mp4" });
    const shareData = { files: [file], text: caption, title: "发布到 TikTok" };
    if (navigator.share && navigator.canShare?.(shareData)) {
      await navigator.share(shareData);
      result.textContent = "已打开手机分享菜单，请选择 TikTok。";
      return;
    }
    const link = document.createElement("a");
    link.href = packageValue.media_url;
    link.download = packageValue.download_filename;
    document.body.append(link);
    link.click();
    link.remove();
    await navigator.clipboard.writeText(caption);
    result.textContent = "视频已下载、文案已复制。现在打开 TikTok 上传即可。";
  }

  async function handoff(job, packageValue, caption, button) {
    const panel = button.closest(".publish-panel");
    const result = $(".publish-result", panel);
    button.disabled = true;
    result.textContent = "正在准备发布……";
    try {
      const mobile = window.matchMedia("(max-width: 760px)").matches || navigator.maxTouchPoints > 1;
      if (mobile) {
        await shareOnMobile(packageValue, caption, result);
      } else {
        const music = packageValue.music_recommendations?.[0] || {};
        const response = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/studio`, {
          method: "POST",
          body: JSON.stringify({
            caption,
            visibility: "everyone",
            music_query: music.tiktok_search_query || "",
            music_title: music.title || "",
            music_artist: music.artist || ""
          })
        });
        result.textContent = response.message || "TikTok Studio 已打开，请确认后发布。";
      }
    } catch (error) {
      result.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  async function loadPublishControls(job, body) {
    const loading = detailBlock("发布准备", "正在读取视频……");
    body.append(loading);
    try {
      const [packageResponse, creatorResult] = await Promise.all([
        api(`/api/workflows/${encodeURIComponent(job.job_id)}/publish-package`),
        api("/api/tiktok/creator-info", { method: "POST" })
          .then(value => ({ creator: value.creator }))
          .catch(error => ({ error: error.message }))
      ]);
      loading.replaceWith(publishControls(job, packageResponse.package, creatorResult));
    } catch (error) {
      loading.replaceWith(detailBlock("发布准备失败", error.message));
    }
  }

  async function loadGallery(job, body) {
    const previewPanel = document.createElement("section");
    previewPanel.className = "gallery-grid";
    previewPanel.textContent = "正在读取图集……";
    body.append(previewPanel);
    const base = `/api/workflows/${encodeURIComponent(job.job_id)}/gallery`;
    try {
      const { gallery } = await api(base);
      if (!previewPanel.isConnected) return;
      previewPanel.replaceChildren();
      gallery.images.forEach((item, index) => {
        const number = index + 1;
        const card = document.createElement("section");
        card.className = "gallery-card";
        const image = document.createElement("img");
        image.loading = "lazy";
        image.src = `${base}/${number}/image`;
        image.alt = `第 ${number} 张图片`;
        const label = document.createElement("p");
        label.textContent = `${number} / ${gallery.images.length} · ${item.width} × ${item.height}${item.motion_file ? " · 实况照片" : ""}`;
        const download = document.createElement("a");
        download.href = `${base}/${number}/image?download=true`;
        download.textContent = "下载图片";
        card.append(image, label, download);
        if (item.motion_file) {
          const video = document.createElement("video");
          video.controls = true;
          video.playsInline = true;
          video.preload = "none";
          video.src = `${base}/${number}/motion`;
          video.poster = image.src;
          video.setAttribute("aria-label", `第 ${number} 张实况照片动态片段`);
          const motionLabel = document.createElement("p");
          motionLabel.textContent = `动态片段 · ${item.motion_width} × ${item.motion_height} · ${item.duration} 秒`;
          const motion = document.createElement("a");
          motion.href = `${base}/${number}/motion?download=true`;
          motion.textContent = "下载动态 MP4";
          card.append(video, motionLabel, motion);
        }
        previewPanel.append(card);
      });
      const launch = makeButton("发布图集到 TikTok", async () => {
        launch.disabled = true;
        try {
          const creatorState = await api("/api/tiktok/creator-info", {method:"POST"})
            .then(value => ({creator:value.creator})).catch(error => ({error:error.message}));
          if (previewPanel.isConnected) {
            const editor = photoPublishControls(job, gallery, creatorState);
            launch.replaceWith(editor);
            previewPanel.remove();
            editor.scrollIntoView({block:"start", behavior:"smooth"});
          }
        } finally { launch.disabled = false; }
      });
      launch.className = "publish-primary";
      body.insertBefore(launch, previewPanel);
    } catch (error) {
      previewPanel.textContent = error.message;
      previewPanel.append(makeButton("重新抓取图集", () => retry(job.job_id)));
    }
  }

  function setBatchDeleteMode(enabled) {
    state.selectionMode = enabled;
    state.selected.clear();
    render();
  }

  function selectAllVisible() {
    const candidates = visibleJobs().filter(canDelete);
    const allSelected = candidates.length && candidates.every(job=>state.selected.has(job.job_id));
    candidates.forEach(job=>allSelected ? state.selected.delete(job.job_id) : state.selected.add(job.job_id));
    render();
  }

  async function deleteSelectedJobs() {
    const count = state.selected.size;
    if (!count || !window.confirm(`确定删除已选的 ${count} 项吗？本地素材和相关任务记录将被永久删除。`)) return;
    confirmBatchDelete.disabled = true;
    try {
      const response = await api("/api/workflows/delete-selected",{
        method:"POST",body:JSON.stringify({job_ids:[...state.selected]})
      });
      const removed = new Set(response.deleted_job_ids || []);
      state.jobs = state.jobs.filter(job=>!removed.has(job.job_id));
      const details = (response.failures || []).slice(0,2).map(value=>value.reason).join("；");
      message.className = response.failure_count ? "error" : "";
      message.textContent = `${response.message || "批量删除完成"}${details ? `：${details}` : ""}`;
      state.selectionMode = false;
      state.selected.clear();
      render();
    } catch(error) {
      message.className = "error";
      message.textContent = error.message;
      confirmBatchDelete.disabled = false;
    }
  }

  function photoPublishControls(job, gallery, creatorState) {
    const panel = document.createElement("section");
    panel.className = "photo-wizard";

    const intro = document.createElement("header");
    intro.className = "photo-wizard-intro";
    const heading = document.createElement("h3");
    heading.textContent = "发布图集到 TikTok";
    const note = document.createElement("p");
    note.textContent = "按三步完成：选图、确认英文文案、设置发布。原图保留，发布副本适配 1080p。";
    intro.append(heading,note);

    const stepLabels = ["选择图片","英文文案","发布设置"];
    const stepBar = document.createElement("nav");
    stepBar.className = "photo-wizard-steps";
    stepBar.setAttribute("aria-label","图集发布步骤");
    const stepButtons = stepLabels.map((label,index)=>{
      const button = makeButton(`${index+1}  ${label}`,()=>{
        if (index <= currentStep) setPhotoStep(index);
      });
      button.className = "photo-step";
      stepBar.append(button);
      return button;
    });

    const pages = stepLabels.map(label=>{
      const page = document.createElement("section");
      page.className = "photo-wizard-page";
      page.setAttribute("aria-label",label);
      panel.append(page);
      return page;
    });

    const orderHeader = document.createElement("div");
    orderHeader.className = "photo-section-head";
    const orderTitle = document.createElement("h4");
    orderTitle.textContent = "选择并排列图片";
    const selectionSummary = document.createElement("span");
    orderHeader.append(orderTitle,selectionSummary);
    const order = document.createElement("div");
    order.className = "photo-order";
    const selected = new Set(gallery.images.slice(0,35).map((_,i)=>i+1));
    let indices = gallery.images.map((_,i)=>i+1);
    let cover = 1;

    function renderOrder() {
      order.replaceChildren();
      const selectedSequence = indices.filter(index=>selected.has(index));
      selectionSummary.textContent = `已选 ${selectedSequence.length} / 35 张`;
      indices.forEach(index => {
        const card = document.createElement("div");
        card.className = "photo-order-card";
        card.classList.toggle("selected", selected.has(index));
        card.dataset.index = index;
        const image = document.createElement("img");
        image.loading = "lazy";
        image.src = `/api/workflows/${encodeURIComponent(job.job_id)}/gallery/${index}/image`;
        image.alt = `待发布第 ${index} 张照片`;
        const badge = document.createElement("b");
        badge.className = "photo-order-badge";
        const selectedPosition = selectedSequence.indexOf(index);
        badge.textContent = selectedPosition >= 0 ? String(selectedPosition + 1) : "";
        badge.hidden = selectedPosition < 0;
        const choose = checkboxControl(`第 ${index} 张`, selected.has(index));
        choose.input.className = "photo-pick";
        choose.input.addEventListener("change", () => {
          if (choose.input.checked) {
            if (selected.size >= 35) {
              choose.input.checked = false;
              return;
            }
            selected.add(index);
            if (!cover) cover = index;
          } else {
            selected.delete(index);
            if (cover === index) cover = indices.find(item=>selected.has(item));
          }
          renderOrder();
        });
        image.addEventListener("click",()=>{
          choose.input.checked = !choose.input.checked;
          choose.input.dispatchEvent(new Event("change"));
        });
        const coverButton = makeButton(index === cover ? "✓ 封面" : "设为封面",()=>{
          cover = index;
          renderOrder();
        });
        coverButton.className = "photo-cover-button";
        coverButton.disabled = !selected.has(index);
        function move(offset) {
          const sequence = indices.filter(item=>selected.has(item));
          const position = sequence.indexOf(index);
          const target = sequence[position+offset];
          if (!target) return;
          const from = indices.indexOf(index);
          const to = indices.indexOf(target);
          [indices[from],indices[to]] = [indices[to],indices[from]];
          renderOrder();
        }
        const up = makeButton("上移",()=>move(-1));
        up.className = "photo-move-up";
        up.disabled = !selected.has(index) || selectedPosition<=0;
        const down = makeButton("下移",()=>move(1));
        down.disabled = !selected.has(index) || selectedPosition<0 || selectedPosition===selectedSequence.length-1;
        const controls = document.createElement("div");
        controls.className = "photo-card-controls";
        const moves = document.createElement("span");
        moves.className = "photo-moves";
        moves.append(up,down);
        controls.append(choose.label,coverButton,moves);
        card.append(image,badge,controls);
        order.append(card);
      });
    }
    renderOrder();
    pages[0].append(orderHeader,order);

    function textField(labelText, kind, limit, value="") {
      const label = document.createElement("label");
      label.className = "photo-field";
      label.textContent = labelText;
      const input = document.createElement(kind);
      input.maxLength = limit;
      input.value = value;
      input.setAttribute("aria-label",labelText);
      if (kind === "textarea") input.rows = 7;
      label.append(input);
      return {label,input};
    }
    const title = textField("英文图集标题（最多 90 字符）","input",90,gallery.title_en || "");
    const caption = textField("英文发布文案（最多 4000 字符）","textarea",4000,gallery.publish_copy_en || gallery.caption_en || "");
    const copySection = document.createElement("section");
    copySection.className = "photo-copy";
    const copyHeading = document.createElement("div");
    copyHeading.className = "photo-section-head";
    const copyTitle = document.createElement("h4");
    copyTitle.textContent = "确认英文发布文案";
    copyHeading.append(copyTitle);
    const translationState = document.createElement("p");
    translationState.className = "photo-translation-state";
    translationState.textContent = gallery.caption_en ? "✓ 英文文案已生成并缓存" : "正在生成英文标题和发布文案……";
    const retryTranslation = makeButton("重试翻译", translateGalleryCopy);
    retryTranslation.className = "photo-translation-retry";
    retryTranslation.hidden = true;
    const original = document.createElement("details");
    original.className = "photo-original-copy";
    const originalSummary = document.createElement("summary");
    originalSummary.textContent = "查看中文原文";
    const originalText = document.createElement("p");
    originalText.textContent = gallery.caption || "原作品没有文案";
    original.append(originalSummary,originalText);
    copySection.append(copyHeading,translationState,title.label,caption.label,retryTranslation,original);
    pages[1].append(copySection);

    async function translateGalleryCopy() {
      retryTranslation.disabled = true;
      retryTranslation.hidden = true;
      translationState.textContent = "正在生成英文标题和发布文案……";
      try {
        const response = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/gallery-translation`, {method:"POST"});
        Object.assign(gallery,response.gallery || {});
        if (!title.input.value.trim()) title.input.value = gallery.title_en || "";
        if (!caption.input.value.trim()) caption.input.value = gallery.publish_copy_en || gallery.caption_en || "";
        translationState.textContent = "✓ 英文文案已生成并缓存";
      } catch(error) {
        translationState.textContent = error.message;
        retryTranslation.hidden = false;
      } finally {
        retryTranslation.disabled = false;
      }
    }

    const creator = creatorState.creator;
    const settings = document.createElement("section");
    settings.className = "photo-settings";
    const settingsHeading = document.createElement("div");
    settingsHeading.className = "photo-section-head";
    const settingsTitle = document.createElement("h4");
    settingsTitle.textContent = "确认发布设置";
    settingsHeading.append(settingsTitle);
    const connection = document.createElement("p");
    connection.className = "photo-connection";
    connection.textContent = creator ? `已连接：${creator.creator_nickname || "TikTok 账号"}` : creatorState.error;
    if (!creator) {
      const link = document.createElement("a");
      link.href = "/api/tiktok/oauth/start";
      link.textContent = "重新连接 TikTok";
      connection.append(" · ",link);
    }
    const privacyLabelElement = document.createElement("label");
    privacyLabelElement.className = "photo-field";
    privacyLabelElement.textContent = "可见性（请手动选择）";
    const privacy = document.createElement("select");
    privacy.className = "photo-privacy";
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "请选择可见性";
    privacy.append(placeholder);
    (creator?.privacy_level_options || []).forEach(value=>{
      const option = document.createElement("option");
      option.value=value;
      option.textContent=privacyLabel(value);
      privacy.append(option);
    });
    privacyLabelElement.append(privacy);
    const comment = checkboxControl("允许评论");
    comment.input.className = "photo-comment";
    comment.input.disabled = !creator || Boolean(creator.comment_disabled);
    const musicModes = document.createElement("fieldset");
    musicModes.className = "photo-music-modes";
    const musicLegend = document.createElement("legend");
    musicLegend.textContent = "音乐方式";
    musicModes.append(musicLegend);
    [
      ["auto", "TikTok 自动推荐", "直接发布，由 TikTok 自动匹配音乐。"],
      ["tiktok_hot", "在 TikTok 选择热歌", "上传到 TikTok 草稿，在手机端选择美国区热歌后发布。"],
      ["none", "不添加音乐", "直接发布静音图集。"]
    ].forEach(([value,labelText,note],index)=>{
      const label = document.createElement("label");
      label.className = "photo-music-option";
      const input = document.createElement("input");
      input.type = "radio";
      input.name = `photoMusic-${job.job_id}`;
      input.value = value;
      input.checked = index===0;
      const copy = document.createElement("span");
      const title = document.createElement("strong");
      title.textContent = labelText;
      const description = document.createElement("small");
      description.textContent = note;
      copy.append(title,description);
      label.append(input,copy);
      musicModes.append(label);
    });
    const selectedMusicMode = ()=>musicModes.querySelector("input:checked")?.value || "auto";
    const confirm = checkboxControl("我已预览所选图片，确认拥有发布权，并同意立即发布及音乐使用声明");
    confirm.input.className = "photo-consent";
    const musicLink = document.createElement("a");
    musicLink.href = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en";
    musicLink.target = "_blank";
    musicLink.rel = "noopener";
    musicLink.textContent = "TikTok 音乐使用声明";

    const aigc = checkboxControl("照片包含 AI 生成内容");
    const commercial = checkboxControl("商业内容披露");
    const own = checkboxControl("推广自己的品牌或业务");
    const brand = checkboxControl("付费合作或推广第三方品牌");
    const policy = checkboxControl("我同意 TikTok 品牌内容政策");
    const policyLink = document.createElement("a");
    policyLink.href = "https://www.tiktok.com/legal/page/global/bc-policy/en";
    policyLink.target = "_blank";
    policyLink.rel = "noopener";
    policyLink.textContent = "查看品牌内容政策";
    const commercialOptions = document.createElement("div");
    commercialOptions.hidden = true;
    commercialOptions.className = "photo-commercial-options";
    commercialOptions.append(own.label,brand.label,policy.label,policyLink);
    commercial.input.addEventListener("change",()=>{
      commercialOptions.hidden = !commercial.input.checked;
      if (!commercial.input.checked) [own,brand,policy].forEach(control=>control.input.checked=false);
    });
    const advanced = document.createElement("details");
    advanced.className = "photo-advanced";
    const advancedSummary = document.createElement("summary");
    advancedSummary.textContent = "高级发布设置";
    advanced.append(advancedSummary,aigc.label,commercial.label,commercialOptions);
    const hint = document.createElement("p");
    hint.className = "photo-publish-hint";
    hint.textContent = "图片下载域名需在开发者后台验证；未审核客户端仍受私密发布限制。";
    const result = document.createElement("p");
    result.className = "publish-result photo-result";
    const statusButton = makeButton("查看发布状态",async ()=>{
      statusButton.disabled = true;
      try {
        const {job:published={}} = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/publish-status`);
        result.textContent = published.status ? `${published.status} ${published.fail_reason || ""}` : "尚未提交";
        submit.disabled = !creator || !(creator.privacy_level_options || []).length ||
          Boolean(published.status && published.status!=="FAILED");
      } catch(error) {result.textContent=error.message;}
      finally {statusButton.disabled=false;}
    });
    statusButton.className = "photo-status-button";
    settings.append(settingsHeading,connection,musicModes,privacyLabelElement,comment.label,confirm.label,musicLink,advanced,hint,statusButton,result);
    pages[2].append(settings);

    const submit = makeButton("确认并发布图集",async ()=>{
      const images = indices.filter(index=>selected.has(index));
      const musicMode = selectedMusicMode();
      const publishMode = musicMode==="tiktok_hot" ? "MEDIA_UPLOAD" : "DIRECT_POST";
      if (!images.length || images.length>35 || !selected.has(cover)) {
        result.textContent = "请选择 1–35 张照片及有效封面。"; setPhotoStep(0); return;
      }
      if ((publishMode==="DIRECT_POST" && !privacy.value) || !confirm.input.checked) {
        result.textContent = publishMode==="DIRECT_POST" ? "请手动选择可见性，并勾选发布确认。" : "请勾选上传确认。"; return;
      }
      if (title.input.value.length>90 || caption.input.value.length>4000) {
        result.textContent = "标题或文案过长，请缩短后发布。"; setPhotoStep(1); return;
      }
      if (!caption.input.value.trim()) {
        result.textContent = "请先生成或填写英文发布文案。"; setPhotoStep(1); return;
      }
      if (commercial.input.checked && !own.input.checked && !brand.input.checked) {
        result.textContent = "请选择推广自己的品牌、第三方品牌或两者。"; return;
      }
      if (brand.input.checked && (!policy.input.checked || privacy.value==="SELF_ONLY")) {
        result.textContent = "品牌合作需确认品牌政策，并选择非私密可见范围。"; return;
      }
      submit.disabled = true;
      result.textContent = "正在提交图集……";
      try {
        await api(`/api/workflows/${encodeURIComponent(job.job_id)}/gallery-publish`,{
          method:"POST", body:JSON.stringify({
            account_binding:creator.account_binding,
            title:title.input.value, description:caption.input.value, image_indices:images,
            cover_index:images.indexOf(cover), publish_mode:publishMode,
            privacy_level:publishMode==="DIRECT_POST" ? privacy.value : "",
            allow_comment:publishMode==="DIRECT_POST" && comment.input.checked,
            auto_add_music:publishMode==="DIRECT_POST" && musicMode==="auto",
            is_aigc:aigc.input.checked,
            commercial_disclosure:publishMode==="DIRECT_POST" && commercial.input.checked,
            brand_organic_toggle:publishMode==="DIRECT_POST" && own.input.checked,
            brand_content_toggle:publishMode==="DIRECT_POST" && brand.input.checked,
            branded_content_policy_confirmed:publishMode==="DIRECT_POST" && policy.input.checked,
            ownership_confirmed:confirm.input.checked, publish_consent:confirm.input.checked,
            music_usage_confirmed:confirm.input.checked
          })
        });
        await waitForDirectPublish(job,result,publishMode==="MEDIA_UPLOAD");
      } catch(error) {
        result.textContent = error.message + "；请先查看发布状态再重试。";
        const stateResult = await api(`/api/workflows/${encodeURIComponent(job.job_id)}/publish-status`).catch(()=>null);
        submit.disabled = !stateResult || !["FAILED",""].includes(stateResult.job?.status || "");
      }
    });
    submit.className = "publish-primary photo-submit";
    submit.disabled = !creator || !(creator.privacy_level_options || []).length ||
      Boolean(job.publish_status && job.publish_status!=="FAILED");

    function syncMusicMode() {
      const draft = selectedMusicMode()==="tiktok_hot";
      privacyLabelElement.hidden = draft;
      comment.label.hidden = draft;
      commercial.label.hidden = draft;
      if (draft) {
        [commercial,own,brand,policy].forEach(control=>{ control.input.checked=false; });
        commercialOptions.hidden = true;
      }
      submit.textContent = draft ? "上传到 TikTok 选择热歌" : "确认并发布图集";
      if (draft && !String(creator?.authorized_scopes || "").split(/[,\s]+/).includes("video.upload")) {
        const reconnect = document.createElement("a");
        reconnect.href = "/api/tiktok/oauth/start";
        reconnect.textContent = "重新连接 TikTok 并授权草稿上传";
        hint.replaceChildren("首次使用热歌模式需要 video.upload 权限。",reconnect);
      } else {
        hint.textContent = draft
          ? "上传完成后，请在手机 TikTok 收件箱打开草稿、选择热歌并发布。"
          : "图片下载域名需在开发者后台验证；未审核客户端仍受私密发布限制。";
      }
    }
    musicModes.querySelectorAll("input").forEach(input=>input.addEventListener("change",syncMusicMode));
    syncMusicMode();

    const footer = document.createElement("footer");
    footer.className = "photo-wizard-footer";
    const back = makeButton("上一步",()=>setPhotoStep(currentStep-1));
    back.className = "photo-back";
    const next = makeButton("下一步",()=>{
      if (currentStep===0) {
        const count = indices.filter(index=>selected.has(index)).length;
        if (!count || count>35 || !selected.has(cover)) {
          selectionSummary.textContent = "请选择 1–35 张照片及有效封面";
          return;
        }
      }
      if (currentStep===1 && !caption.input.value.trim()) {
        translationState.textContent = "请先生成或填写英文发布文案";
        caption.input.focus();
        return;
      }
      setPhotoStep(currentStep+1);
    });
    next.className = "photo-next";
    footer.append(back,next,submit);

    let currentStep = 0;
    function setPhotoStep(nextStep) {
      currentStep = Math.max(0,Math.min(pages.length-1,nextStep));
      pages.forEach((page,index)=>{ page.hidden = index!==currentStep; });
      stepButtons.forEach((button,index)=>{
        button.classList.toggle("active",index===currentStep);
        button.classList.toggle("done",index<currentStep);
        button.setAttribute("aria-current",index===currentStep ? "step" : "false");
      });
      back.hidden = currentStep===0;
      next.hidden = currentStep===pages.length-1;
      submit.hidden = currentStep!==pages.length-1;
      panel.scrollIntoView({block:"start",behavior:"smooth"});
    }

    panel.prepend(intro,stepBar);
    panel.append(footer);
    setPhotoStep(0);
    if (!gallery.caption_en) window.setTimeout(translateGalleryCopy,0);
    return panel;
  }

  function openJob(job) {
    const result = job.result || {};
    drawer.classList.toggle("gallery-drawer", isGallery(job));
    $("#drawerTitle").textContent = taskTitle(job);
    const body = $("#drawerBody");
    body.replaceChildren();
    if (isGallery(job) && job.status === "completed") loadGallery(job, body);
    else if (["ready", "completed"].includes(job.status)) loadPublishControls(job, body);
    const status = document.createElement("p");
    status.className = `drawer-status${job.error ? " error" : ""}`;
    status.textContent = `${labels[job.status] || job.status}：${job.message || ""}`;
    body.append(
      status,
      detailBlock(isGallery(job) ? "原作品文案" : "英文发布文案", result.caption),
      detailBlock("处理方式", isGallery(job) ? "按序保存图片和实况动态，不做语音识别或配音" : result.effective_mode === "dubbed" ? "英文配音 + 英文字幕" : labels[job.mode] || job.mode)
    );
    const videoActions = document.createElement("div");
    videoActions.className = "task-actions";
    addVideoActions(job, videoActions);
    body.append(videoActions);
    if (job.error) body.append(detailBlock("错误信息", job.error));
    if (result.music_recommendations?.length) {
      body.append(detailBlock("热点音乐建议", result.music_recommendations.map(song => `${song.title || ""} — ${song.artist || ""}`).join("\n")));
    }
    if (!drawer.open) drawer.showModal();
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
    return state.jobs.some(job => ["queued", "running"].includes(job.status)
      || ["QUEUED", "PROCESSING_UPLOAD", "PROCESSING_DOWNLOAD", "SEND_TO_USER_INBOX"].includes(job.publish_status));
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
  batchDelete.addEventListener("click",()=>setBatchDeleteMode(true));
  $("#cancelBatchDelete").addEventListener("click",()=>setBatchDeleteMode(false));
  $("#selectAllVisible").addEventListener("click",selectAllVisible);
  confirmBatchDelete.addEventListener("click",deleteSelectedJobs);
  $("#closeDrawer").addEventListener("click", () => drawer.close());
  drawer.addEventListener("click", event => { if (event.target === drawer) drawer.close(); });
  window.addEventListener("pagehide", () => clearTimeout(state.pollTimer));

  restoreMode();
  loadJobs().then(schedulePoll).catch(error => {
    message.className = "error";
    message.textContent = error.message;
  });
})();

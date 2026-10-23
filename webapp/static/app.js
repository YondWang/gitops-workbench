const state = {
  session: null,
  config: null,
  repositories: [],
  branches: [],
  tags: [],
  simosTags: [],
  commonRefs: null,
  log: [],
  pendingVersionTag: null,
  pendingVersionTimer: null,
  residentPackage: null,
  residentPackageTimer: null,
  residentPackageRefreshedAt: null,
  schedules: [],
  scheduleRuns: [],
  featurePackageRuns: [],
  hotfixBaseTags: [],
  hotfixBranches: [],
  hotfixRuns: [],
  hotfixPollTimer: null,
  accounts: [],
  selectedScheduleRunId: null,
  schedulePreviews: {},
  configBranches: [],
  simTestTasks: [],
  expandedSimTestIds: new Set(),
};

const RESIDENT_PACKAGE_TAG_RE = /^[A-Za-z0-9._-]+_[VvFfTt]?\d+(?:\.\d+)+_\d{12}$/;

const $ = (selector) => document.querySelector(selector);
let featurePackageSubmitting = false;
let featureCreating = false;

function setFeaturePackageSubmitting(form, submitting) {
  featurePackageSubmitting = submitting;
  form?.querySelectorAll("input, select, textarea, button").forEach((control) => {
    control.disabled = submitting;
  });
  const button = form?.querySelector("#createFeaturePackageBtn");
  if (button) button.textContent = submitting ? "创建中，请稍候…" : "创建测试包";
}

function showFeaturePackageResult(result, failed = false) {
  const modal = $("#featurePackageResultModal");
  if (!modal) return;
  const error = result?.error || result?.message || "请求未能完成，请稍后重试";
  const version = result?.version || result?.build_id || result?.run?.version || result?.run?.build_id || "";
  const pipeline = result?.pipeline?.web_url || result?.run?.pipeline?.web_url || result?.run?.pipeline_url || "";
  modal.classList.toggle("modal-success", !failed);
  modal.classList.toggle("modal-error", failed);
  $("#featurePackageResultTitle").textContent = failed ? "Feature 测试包创建失败" : "Feature 测试包创建成功";
  $("#featurePackageResultIcon").textContent = failed ? "!" : "✓";
  $("#featurePackageResultMessage").textContent = failed ? `具体原因：${error}` : "流水线已创建，请在构建记录中查看后续状态。";
  $("#featurePackageResultVersion").textContent = version ? `测试包版本：${version}` : "";
  const link = $("#featurePackageResultPipeline");
  link.hidden = !pipeline;
  link.href = pipeline || "#";
  modal.hidden = false;
  modal.classList.add("open");
  document.body.classList.add("modal-open");
  $("#featurePackageResultClose")?.focus();
}

function closeFeaturePackageResult() {
  const modal = $("#featurePackageResultModal");
  if (!modal) return;
  modal.classList.remove("open");
  modal.hidden = true;
  document.body.classList.remove("modal-open");
}

async function handleFeaturePackageSubmit(form) {
  if (featurePackageSubmitting) return;
  // FormData excludes disabled controls. Capture the complete payload before
  // locking the form so ref/baseline/cloud_category are still submitted.
  const body = operationBody(form);
  setFeaturePackageSubmitting(form, true);
  try {
    const result = await postJson("/api/feature-package/create", body);
    appendLog("创建 Feature 测试包", summarizeOperationResult(result));
    const failed = result?.ok === false;
    showFeaturePackageResult(result, failed);
    if (!failed) {
      await refreshAll().catch((error) => appendLog("刷新 Feature 构建记录失败", error.message));
    }
  } catch (error) {
    appendLog("创建 Feature 测试包失败", error.message);
    showFeaturePackageResult({ error: error.message }, true);
  } finally {
    setFeaturePackageSubmitting(form, false);
  }
}

function setFeatureCreating(form, creating) {
  featureCreating = creating;
  form?.querySelectorAll("input, select, textarea, button").forEach((control) => {
    control.disabled = creating;
  });
  const button = form?.querySelector("#createFeatureBtn");
  if (button) button.textContent = creating ? "创建中，请稍候…" : "创建 feature 分支";
}

function featureResultBranch(result) {
  const executed = result?.results?.find((item) => item?.result?.branch)?.result?.branch;
  if (executed) return executed;
  return result?.precheck?.find((item) => item?.context?.branch)?.context?.branch || "";
}

function featureResultFailureReason(result) {
  const items = [...(result?.precheck || []), ...(result?.results || [])];
  const errors = items
    .filter((item) => item && item.ok === false && item.error)
    .map((item) => `${item.repository?.id || "仓库"}：${item.error}`);
  return errors.join("；") || result?.error || result?.message || "请求未能完成，请稍后重试";
}

function showFeatureResult(result, failed = false) {
  const modal = $("#featureResultModal");
  if (!modal) return;
  const branch = featureResultBranch(result);
  modal.classList.toggle("modal-success", !failed);
  modal.classList.toggle("modal-error", failed);
  $("#featureResultTitle").textContent = failed ? "Feature 分支创建失败" : "Feature 分支创建成功";
  $("#featureResultIcon").textContent = failed ? "!" : "✓";
  $("#featureResultMessage").textContent = failed
    ? `具体原因：${featureResultFailureReason(result)}`
    : "分支已创建，可在远端分支列表中查看。";
  $("#featureResultBranch").textContent = branch ? `分支：${branch}` : "";
  modal.hidden = false;
  modal.classList.add("open");
  document.body.classList.add("modal-open");
  $("#featureResultClose")?.focus();
}

function closeFeatureResult() {
  const modal = $("#featureResultModal");
  if (!modal) return;
  modal.classList.remove("open");
  modal.hidden = true;
  document.body.classList.remove("modal-open");
}

async function handleFeatureCreateSubmit(form) {
  if (featureCreating) return;
  const body = operationBody(form);
  setFeatureCreating(form, true);
  try {
    const result = await postJson("/api/feature/create", body);
    appendLog("创建 feature", summarizeOperationResult(result));
    const failed = result?.ok === false;
    showFeatureResult(result, failed);
    if (!failed) {
      await refreshAll().catch((error) => appendLog("刷新失败", error.message));
    }
  } catch (error) {
    appendLog("创建 feature 失败", error.message);
    showFeatureResult({ error: error.message }, true);
  } finally {
    setFeatureCreating(form, false);
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.error || response.statusText);
  }
  return data;
}

function postJson(path, body) {
  return api(path, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

function formValues(form) {
  const data = Object.fromEntries(new FormData(form).entries());
  form.querySelectorAll("select[multiple]").forEach((select) => {
    data[select.name] = Array.from(select.selectedOptions, (option) => option.value);
  });
  form.querySelectorAll('input[type="checkbox"]').forEach((input) => {
    if (input.name === "config_matrix") return;
    data[input.name] = input.checked;
  });
  const matrixInputs = Array.from(form.querySelectorAll('input[name="config_matrix"]'));
  if (matrixInputs.length) {
    const matrixToggle = form.elements.config_matrix_enabled;
    data.config_matrix_enabled = matrixToggle ? Boolean(matrixToggle.checked) : true;
    data.config_matrix = matrixInputs.map((input) => {
      const [config_ref, label] = String(input.value || "").split(":");
      return { config_ref, label, enabled: input.checked };
    });
  }
  form.querySelectorAll('select[multiple]').forEach((select) => {
    data[select.name] = Array.from(select.selectedOptions).map((option) => option.value).filter(Boolean);
  });
  const repositoryInputs = Array.from(form.querySelectorAll('input[name="repository_ids"]'));
  if (repositoryInputs.length) {
    data.repository_ids = repositoryInputs
      .filter((input) => input.type === "hidden" || input.checked)
      .map((input) => input.value)
      .filter(Boolean);
  }
  return data;
}

function operationBody(form) {
  return formValues(form);
}

function simosRepository() {
  return state.repositories.find((repo) => repo.id === "simos") || null;
}

function configRepository() {
  return state.repositories.find((repo) => repo.id === "config" || String(repo.project || "").toLowerCase() === "os/config") || null;
}

function appendLog(title, payload) {
  const stamp = new Date().toLocaleTimeString();
  const body = typeof payload === "string" ? payload : JSON.stringify(payload, null, 2);
  state.log.unshift(`[${stamp}] ${title}\n${body}`);
  $("#logOutput").textContent = state.log.join("\n\n");
}

function setText(selector, value) {
  const element = $(selector);
  if (element) element.textContent = value;
}

function isSchedulesViewActive() {
  return Boolean(state.session && $("#schedules")?.classList.contains("active-view"));
}

function formatClientTimestamp(value) {
  if (!value) return "-";
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function safeUrl(value) {
  if (!value) return "";
  try {
    const url = new URL(String(value), window.location.origin);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}

function isResidentPackageTag(tag) {
  return RESIDENT_PACKAGE_TAG_RE.test(String(tag || ""));
}

function tagNameFromOperationResult(body, result) {
  if (result?.tag_name) return result.tag_name;
  const precheckTag = result?.precheck?.find((item) => item?.context?.tag_name)?.context?.tag_name;
  if (precheckTag) return precheckTag;
  const resultTag = result?.results?.find((item) => item?.result?.tag_name || item?.result?.tag?.name)?.result;
  return resultTag?.tag_name || resultTag?.tag?.name || body?.tag_name || "";
}

function residentStatusText(status) {
  const value = String(status || "");
  if (value === "success" || value === "ready") return "成功";
  if (value === "failed" || value === "error") return "失败";
  if (value === "checking") return "查询中";
  if (value === "pending_or_missing") return "构建中/未找到";
  if (value === "pending" || value === "created" || value === "queued") return "等待中";
  if (value === "running" || value === "building") return "运行中";
  if (value === "canceled" || value === "cancelled") return "已取消";
  if (value === "skipped") return "已跳过";
  return value || "未知";
}

function residentStatusClass(status) {
  const value = String(status || "");
  if (value === "success" || value === "ready") return "badge ok";
  if (value === "failed" || value === "error") return "badge error";
  return "badge muted";
}

function residentPipelineUrl(packageInfo) {
  return (
    packageInfo?.pipeline_url ||
    packageInfo?.job_url ||
    packageInfo?.web_url ||
    packageInfo?.pipeline?.web_url ||
    packageInfo?.job?.web_url ||
    ""
  );
}

function residentArtifactUrl(packageInfo) {
  const value = packageInfo?.artifact_url || packageInfo?.download_url || packageInfo?.artifact_path || "";
  return String(value).startsWith("http") ? value : "";
}

function packageShaSummary(packageInfo) {
  if (packageInfo?.sha256) return packageInfo.sha256;
  const packages = packageInfo?.packages || {};
  return Object.entries(packages)
    .map(([name, item]) => `${name}:${item?.sha256 || item?.md5 || "-"}`)
    .join("  ");
}

function residentProgressSummary(progress) {
  if (!progress || typeof progress !== "object") return "暂无进度";
  const total = Number(progress.total || 0);
  const completed = Number(progress.completed || 0);
  const running = Number(progress.running || 0);
  const pending = Number(progress.pending || 0);
  const failed = Number(progress.failed || 0);
  return `已完成 ${completed}/${total} · 运行 ${running} · 等待 ${pending} · 失败 ${failed}`;
}

function residentJobTime(job) {
  const started = job?.started_at || "-";
  const finished = job?.finished_at || "";
  const duration = job?.duration_seconds;
  const durationText = Number.isFinite(Number(duration)) ? ` · ${Number(duration)} 秒` : "";
  return `${started}${finished ? ` → ${finished}` : ""}${durationText}`;
}

function renderResidentJobs(jobs) {
  const body = $("#residentPackageJobsBody");
  if (!body) return;
  const items = Array.isArray(jobs) ? jobs : [];
  body.innerHTML =
    items
      .map(
        (job) => {
          const jobUrl = safeUrl(job?.web_url);
          return `
          <tr>
            <td><strong>${escapeHtml(job?.name || job?.id || "-")}</strong>${job?.artifacts_available ? '<div class="meta">有构建产物</div>' : ""}</td>
            <td>${escapeHtml(job?.stage || "-")}</td>
            <td><span class="${residentStatusClass(job?.status)}">${escapeHtml(residentStatusText(job?.status))}</span></td>
            <td class="resident-job-time">${escapeHtml(residentJobTime(job))}</td>
            <td>${jobUrl ? `<a href="${escapeHtml(jobUrl)}" target="_blank" rel="noreferrer">打开</a>` : "-"}</td>
          </tr>
        `;
        },
      )
      .join("") || `<tr><td colspan="5">暂无 Job 信息</td></tr>`;
}

function residentPackageIsInProgress(packageInfo) {
  const active = packageInfo?.progress?.active;
  if (active === true || active === 1 || active === "true" || active === "1") return true;
  const status = String(packageInfo?.status || packageInfo?.pipeline?.status || "").toLowerCase();
  return ["checking", "pending_or_missing", "pending", "created", "queued", "running", "building", "tagging", "merging_version_mr", "waiting_version_mr", "waiting_version_mr_retry"].includes(status);
}

function renderResidentPackage() {
  const panel = $("#residentPackagePanel");
  if (!panel) return;
  const packageInfo = state.residentPackage;
  panel.classList.toggle("hidden", !packageInfo);
  if (!packageInfo) return;

  const pipeline = packageInfo.pipeline || {};
  const status = packageInfo.status || pipeline.status || "checking";
  const badge = $("#residentPackageStatus");
  if (badge) {
    badge.textContent = residentStatusText(status);
    badge.className = residentStatusClass(status);
  }
  setText("#residentPackageTag", packageInfo.tag || "-");
  setText("#residentPackagePath", packageInfo.cloud_dir || packageInfo.artifact_path || `/data/simos-ci/artifacts/${packageInfo.tag || "<tag>"}/resident.tar.gz`);
  setText("#residentPackageSha", packageShaSummary(packageInfo) || "-");
  setText("#residentPackageBuiltAt", packageInfo.published_at || packageInfo.built_at || packageInfo.finished_at || "-");
  setText("#residentPackagePipelineSummary", `${pipeline.id || pipeline.iid ? `#${pipeline.id || pipeline.iid} · ` : ""}${residentStatusText(pipeline.status || packageInfo.pipeline_status || status)}`);
  setText("#residentPackageProgress", residentProgressSummary(packageInfo.progress));
  setText("#residentPackageRefreshedAt", formatClientTimestamp(state.residentPackageRefreshedAt));
  setText("#residentPackageMeta", packageInfo.message || packageInfo.error || "Tag Pipeline 会在 GitLab Runner 上自动构建 resident.tar.gz");

  const pipelineUrl = safeUrl(residentPipelineUrl(packageInfo));
  const link = $("#residentPackagePipelineLink");
  if (link) {
    link.classList.toggle("hidden", !pipelineUrl);
    link.href = pipelineUrl || "#";
  }

  const artifactUrl = safeUrl(residentArtifactUrl(packageInfo));
  const artifactLink = $("#residentPackageArtifactLink");
  artifactLink?.classList.toggle("hidden", !artifactUrl);
  if (artifactLink) {
    artifactLink.href = artifactUrl || "#";
  }
  renderResidentJobs(packageInfo.jobs);
}

function clearResidentPackagePoll() {
  if (state.residentPackageTimer) {
    clearTimeout(state.residentPackageTimer);
  }
  state.residentPackageTimer = null;
}

function scheduleResidentPackagePoll(tag) {
  clearResidentPackagePoll();
  if (!isSchedulesViewActive() || state.residentPackage?.tag !== tag || !residentPackageIsInProgress(state.residentPackage)) return;
  state.residentPackageTimer = setTimeout(() => fetchResidentPackage(tag), 5000);
}

async function fetchResidentPackage(tag) {
  if (!isResidentPackageTag(tag) || !isSchedulesViewActive()) {
    clearResidentPackagePoll();
    return;
  }
  const previousPackage = state.residentPackage;
  const previousStatus = previousPackage?.status || "";
  const wasTracking = previousPackage?.tag === tag && residentPackageIsInProgress(previousPackage);
  try {
    const data = await api(`/api/resident-packages?tag=${encodeURIComponent(tag)}`);
    if (!isSchedulesViewActive() || (state.residentPackage?.tag && state.residentPackage.tag !== tag)) {
      clearResidentPackagePoll();
      return;
    }
    state.residentPackage = data;
    state.residentPackageRefreshedAt = new Date();
    renderResidentPackage();
    if (residentPackageIsInProgress(data)) {
      scheduleResidentPackagePoll(tag);
      return;
    }
    clearResidentPackagePoll();
    if (previousStatus !== data.status) {
      appendLog("resident 包状态", data);
      await refreshSchedules();
    }
  } catch (error) {
    if (!isSchedulesViewActive() || (state.residentPackage?.tag && state.residentPackage.tag !== tag)) {
      clearResidentPackagePoll();
      return;
    }
    state.residentPackage = {
      ...(previousPackage?.tag === tag ? previousPackage : {}),
      tag,
      status: previousPackage?.status || "checking",
      artifact_path: previousPackage?.artifact_path || `/data/simos-ci/artifacts/${tag}/resident.tar.gz`,
      message: "resident 包状态暂时查询失败，将自动重试",
      error: error.message,
    };
    state.residentPackageRefreshedAt = new Date();
    renderResidentPackage();
    if (wasTracking) {
      scheduleResidentPackagePoll(tag);
    } else {
      clearResidentPackagePoll();
    }
  }
}

function watchResidentPackage(tag) {
  if (!isResidentPackageTag(tag)) return;
  clearResidentPackagePoll();
  state.residentPackageRefreshedAt = null;
  state.residentPackage = {
    tag,
    status: "checking",
    artifact_path: `/data/simos-ci/artifacts/${tag}/resident.tar.gz`,
    message: "正在等待 GitLab Tag Pipeline 生成 resident 包",
  };
  renderResidentPackage();
  appendLog("已触发 resident 包状态跟踪", {
    tag,
    artifact_path: state.residentPackage.artifact_path,
  });
  if (isSchedulesViewActive()) fetchResidentPackage(tag);
}

function showLoginMessage(text, isError = false) {
  const message = $("#loginMessage");
  message.textContent = text || "";
  message.className = `message ${isError ? "error" : "ok"}`;
}

function switchView(viewId) {
  document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === viewId));
  document.querySelectorAll(".view").forEach((view) => view.classList.toggle("active-view", view.id === viewId));
  clearHotfixPoll();
  if (viewId === "hotfix") {
    clearResidentPackagePoll();
    if (state.session) {
      refreshHotfix().catch((error) => appendLog("刷新 Hotfix 记录失败", error.message));
    }
    return;
  }
  if (viewId === "simtests") {
    clearResidentPackagePoll();
    fillSimTestTagOptions();
    renderSimTestTasks();
    if (state.session) {
      refreshSimTests().catch((error) => appendLog("刷新自动化测试任务失败", error.message));
    }
    return;
  }
  if (viewId !== "schedules") {
    clearResidentPackagePoll();
    return;
  }
  if (state.session) {
    refreshSchedules().catch((error) => appendLog("刷新自动任务失败", error.message));
  }
}

function renderSession() {
  const loggedIn = Boolean(state.session);
  $("#loginView").classList.toggle("hidden", loggedIn);
  $("#appView").classList.toggle("hidden", !loggedIn);
  if (!loggedIn) {
    clearResidentPackagePoll();
    return;
  }

  $("#currentUser").textContent = state.session.username;
  $("#currentRole").textContent = state.session.role;
  $("#currentRole").className = `badge ${state.session.role === "admin" ? "ok" : "muted"}`;

  const isAdmin = state.session.role === "admin";
  const permissions = state.config?.roles?.[state.session.role] || [];
  const canCreateFeaturePackage = permissions.includes("create_feature_package");
  document.querySelectorAll("[data-admin-only]").forEach((el) => el.classList.toggle("hidden", !isAdmin));
  document.querySelectorAll("[data-user-block]").forEach((el) => el.classList.toggle("hidden", isAdmin));
  document.querySelectorAll("[data-feature-package-only]").forEach((el) => el.classList.toggle("hidden", !canCreateFeaturePackage));
  document.querySelectorAll("[data-feature-package-denied]").forEach((el) => el.classList.toggle("hidden", canCreateFeaturePackage));
  const simPackageEnabled = state.config?.sim_package_enabled !== false;
  document.querySelectorAll("[data-sim-package-ui]").forEach((el) => el.classList.toggle("hidden", !simPackageEnabled || !isAdmin));
  if (!isAdmin && ["release", "bugfix", "tag", "hotfix", "schedules", "simtests", "repositories", "accounts"].some((id) => $(`#${id}`)?.classList.contains("active-view"))) {
    switchView("overview");
  }
  syncSimPackageControls();
}

function renderAccounts() {
  if (!state.accounts.length && !$("#accounts")?.classList.contains("active-view")) return;
  const body = $("#accountsBody");
  if (!body) return;
  const currentUser = state.session?.username || "";
  setText("#accountCount", String(state.accounts.length));
  body.innerHTML =
    state.accounts
      .map(
        (account) => `
          <tr>
            <td><strong>${escapeHtml(account.username)}</strong>${account.username === currentUser ? ' <span class="badge muted">当前</span>' : ""}</td>
            <td><span class="pill">${escapeHtml(account.role)}</span></td>
            <td class="account-actions">
              <button type="button" class="secondary small" data-edit-account="${escapeHtml(account.username)}">编辑</button>
              <button type="button" class="danger small" data-delete-account="${escapeHtml(account.username)}">删除</button>
            </td>
          </tr>
        `,
      )
      .join("") || `<tr><td colspan="3">暂无账号，请先添加。</td></tr>`;
}

function fillAccountForm(account) {
  const editing = Boolean(account);
  $("#accountEditingUsername").value = account?.username || "";
  $("#accountFormTitle").textContent = editing ? `编辑账号：${account.username}` : "添加账号";
  $("#accountForm").elements.username.value = account?.username || "";
  $("#accountForm").elements.username.disabled = editing;
  $("#accountForm").elements.role.value = account?.role || "user";
  $("#accountForm").elements.password.value = "";
  $("#accountForm").elements.password.required = !editing;
  $("#accountPasswordHint").textContent = editing
    ? "留空表示不修改密码。"
    : "创建账号时必填密码，不允许使用默认密码。";
  const message = $("#accountFormMessage");
  if (message) {
    message.textContent = "";
    message.className = "message";
  }
}

function resetAccountForm() {
  fillAccountForm(null);
}

async function saveAccount(form) {
  const editingUsername = $("#accountEditingUsername").value;
  const values = formValues(form);
  const message = $("#accountFormMessage");
  try {
    if (editingUsername) {
      const result = await api(`/api/accounts/${encodeURIComponent(editingUsername)}`, {
        method: "PUT",
        body: JSON.stringify(values),
      });
      appendLog("更新账号", result);
    } else {
      const result = await postJson("/api/accounts", {
        username: values.username,
        role: values.role,
        password: values.password,
      });
      appendLog("添加账号", result);
      resetAccountForm();
    }
    await refreshAll();
    if (message) {
      message.textContent = "账号已保存。";
      message.className = "message ok";
    }
  } catch (error) {
    appendLog("保存账号失败", error.message);
    if (message) {
      message.textContent = error.message;
      message.className = "message error";
    }
  }
}

async function deleteAccount(username) {
  if (!confirm(`确认删除账号 ${username}？此操作不可撤销。`)) return;
  try {
    const result = await api(`/api/accounts/${encodeURIComponent(username)}`, { method: "DELETE" });
    appendLog("删除账号", result);
    await refreshAll();
  } catch (error) {
    appendLog("删除账号失败", error.message);
  }
}

function renderConfig() {
  if (!state.config) return;
  const repositories = businessRepositories();
  $("#projectName").textContent = repositories.length ? `已启用 ${repositories.length} 个业务仓库` : "暂无业务仓库";
  $("#configOutput").textContent = JSON.stringify(state.config, null, 2);
}

function renderRepositories() {
  $("#repoCount").textContent = String(state.repositories.length);
  $("#repositoriesBody").innerHTML =
    state.repositories
      .map(
        (repo) => `
          <tr>
            <td><code>${escapeHtml(repo.id)}</code></td>
            <td>
              <strong>${escapeHtml(repo.name)}</strong>
              <div class="meta">${escapeHtml(repo.base_url)} / ${escapeHtml(repo.project)}</div>
            </td>
            <td><code>${escapeHtml(repo.submodule_path || (repo.id === "simos" || repo.id === "config" ? "不适用" : `src/${repo.id}`))}</code></td>
            <td><code>${escapeHtml(String(repo.revision_bit || "—"))}</code></td>
            <td>${repo.token_loaded ? "已加载" : "未加载"} <div class="meta">${escapeHtml(repo.token_env)}</div></td>
            <td>${repo.enabled ? "启用" : "停用"}</td>
            <td>
              <button class="secondary small" data-edit-repo="${escapeHtml(repo.id)}">编辑</button>
              <button class="danger small" data-delete-repo="${escapeHtml(repo.id)}">删除</button>
            </td>
          </tr>
        `,
      )
      .join("") || `<tr><td colspan="7">暂无仓库配置</td></tr>`;
}

function renderSchedules() {
  const currentId = $("#scheduleForm")?.elements.id?.value || "";
  const schedule = state.schedules.find((item) => item.id === currentId) || null;
  const status = $("#scheduleStatus");
  if (status) {
    status.textContent = schedule ? (schedule.enabled ? "已启用" : "已停用") : "编辑中";
    status.className = schedule?.enabled ? "badge ok" : "badge muted";
  }
  renderSchedulePreviewFromForm();
  renderScheduleList();
  renderScheduleRuns();
}

function renderFeaturePackageRuns() {
  const body = $("#featurePackageRunsBody");
  if (!body) return;
  body.innerHTML = state.featurePackageRuns.map((run) => {
    const pipeline = run.pipeline_url
      ? `<a href="${escapeHtml(run.pipeline_url)}" target="_blank" rel="noreferrer">#${escapeHtml(run.pipeline_id || "-")}</a>`
      : "-";
    const cloudDir = run.nextcloud?.cloud_dir || run.result?.nextcloud?.cloud_dir || "-";
    return `<tr data-run-id="${escapeHtml(run.id || "")}">
      <td><code>${escapeHtml(run.version || "-")}</code></td>
      <td><code>${escapeHtml(run.source_ref || "-")}</code></td>
      <td>${escapeHtml(run.operator || "-")}</td>
      <td><span class="pill">${escapeHtml(run.status || "queued")}</span></td>
      <td>${pipeline}</td>
      <td><code>${escapeHtml(cloudDir)}</code></td>
      <td data-admin-only class="${state.session?.role === "admin" ? "" : "hidden"}"><button type="button" class="danger feature-run-delete" data-run-id="${escapeHtml(run.id || "")}">删除</button></td>
    </tr>`;
  }).join("") || '<tr><td colspan="7">暂无构建记录</td></tr>';
}

function renderScheduleList() {
  const body = $("#scheduleListBody");
  if (!body) return;
  setText("#scheduleCount", String(state.schedules.length));
  body.innerHTML =
    state.schedules
      .map(
        (schedule) => {
          const preview = state.schedulePreviews[schedule.id];
          const previewHtml = renderSchedulePreview(preview);
          return `
          <tr>
            <td>
              <strong>${escapeHtml(schedule.name || schedule.id)}</strong>
              <div class="meta"><code>${escapeHtml(schedule.id)}</code> ${schedule.enabled ? "启用" : "停用"}</div>
            </td>
            <td><code>${escapeHtml(schedule.daily_time || timeFromCron(schedule.cron || "0 16 * * *"))}</code><div class="meta">${escapeHtml(schedule.timezone || "Asia/Shanghai")}</div></td>
            <td><code>${escapeHtml(schedule.default_ref || "-")}</code><div class="meta">config: ${escapeHtml(configMatrixLabel(schedule))} · ${escapeHtml(versionPrefixLabel(schedule))}</div></td>
            <td class="schedule-preview-cell">${previewHtml}</td>
            <td>
              <button class="secondary small" type="button" data-edit-schedule="${escapeHtml(schedule.id)}">编辑</button>
              <button class="danger small" type="button" data-delete-schedule="${escapeHtml(schedule.id)}">删除</button>
            </td>
          </tr>
        `;
        },
      )
      .join("") || `<tr><td colspan="5">暂无自动任务</td></tr>`;
}

function renderComponentResolutions(resolutions) {
  const panel = $("#componentResolutionPanel");
  const content = $("#componentResolutionContent");
  const rows = Array.isArray(resolutions) ? resolutions : [];
  panel?.classList.toggle("hidden", rows.length === 0);
  if (!content || rows.length === 0) return;

  content.innerHTML = `
    <table>
      <thead><tr><th>仓库</th><th>请求来源</th><th>实际来源</th><th>模式</th><th>Commit</th></tr></thead>
      <tbody>${rows
        .map(
          (item) => `
            <tr>
              <td>${escapeHtml(item.repository_name || item.repository_id || "-")}</td>
              <td><code>${escapeHtml(item.requested_ref || "-")}</code></td>
              <td><code>${escapeHtml(item.resolved_ref || "-")}</code></td>
              <td>${escapeHtml(
                item.resolution === "fallback_release" || item.resolution === "fallback_ref"
                  ? `回退 ${item.resolved_ref || "-"}`
                  : "请求分支",
              )}</td>
              <td><code>${escapeHtml(String(item.commit_id || "").slice(0, 12) || "-")}</code></td>
            </tr>`,
        )
        .join("")}</tbody>
    </table>`;
}

function renderSchedulePreview(preview) {
  if (!preview) return `<span class="meta">暂无预览</span>`;
  if (preview.error || preview.ok === false) {
    return `<span class="schedule-preview-error">预览失败：${escapeHtml(preview.error || "未返回可用预览")}</span>`;
  }
  return `
    <strong><code>${escapeHtml(preview.tag_name || preview.version || "-")}</code></strong>
    ${preview.version && preview.tag_name ? `<div class="meta">版本：${escapeHtml(preview.version)}</div>` : ""}
    <div class="meta">来源：${escapeHtml(preview.source_ref || "-")}</div>
    <div class="meta">config：${escapeHtml(configMatrixLabel(preview))}</div>
    <div class="meta">计算于：${escapeHtml(preview.calculated_at || "-")}</div>
  `;
}

function nonHotfixReleaseRuns() {
  return state.scheduleRuns.filter((run) => !run.hotfix);
}

function renderScheduleRuns() {
  const body = $("#scheduleRunsBody");
  if (!body) return;
  const selectedRun = selectedResidentRun();
  body.innerHTML =
    nonHotfixReleaseRuns()
      .slice(0, 20)
      .map(
        (run) => `
          <tr class="${run.id === selectedRun?.id ? "selected-schedule-run" : ""}"${run.tag_name ? ` data-select-resident-run="${escapeHtml(run.id)}" role="button" tabindex="0" aria-selected="${run.id === selectedRun?.id}"` : ""}>
            <td><span class="${releaseRunStatusClass(run.status)}">${escapeHtml(releaseRunStatusText(run.status))}</span></td>
            <td><code>${escapeHtml(run.tag_name || "-")}</code><div class="meta">${escapeHtml(run.started_at || "")}</div></td>
            <td><code>${escapeHtml(run.source_ref || run.ref || "-")}</code><div class="meta">config: ${escapeHtml(configMatrixLabel(run))} · ${escapeHtml(run.release_version || run.version || "")}</div><div class="meta">OTA: ${escapeHtml((run.ota_target_envs || []).join("、") || "未注册")}</div></td>
            <td>
              <code>${escapeHtml(run.cloud_dir || run.error || "-")}</code>
              ${renderVersionMerge(run)}
            </td>
            <td>${renderSimTaskBadge(run)}</td>
            <td><button class="danger small" type="button" data-delete-run="${escapeHtml(run.id)}">删除</button></td>
          </tr>
        `,
      )
      .join("") || `<tr><td colspan="6">暂无运行记录</td></tr>`;
  renderComponentResolutions(selectedRun?.component_resolutions);
  if (!selectedRun?.tag_name) {
    clearResidentPackagePoll();
    state.residentPackage = null;
    state.residentPackageRefreshedAt = null;
    renderResidentPackage();
    return;
  }
  if (!state.residentPackage || state.residentPackage.tag !== selectedRun.tag_name) {
    clearResidentPackagePoll();
    state.residentPackage = {
      tag: selectedRun.tag_name,
      status: selectedRun.status === "published" ? "ready" : "checking",
      artifact_path: selectedRun.cloud_dir || `/data/simos-ci/artifacts/${selectedRun.tag_name}/resident.tar.gz`,
      message: ["merging_version_mr", "waiting_version_mr_retry", "auto_merge_failed", "waiting_version_mr"].includes(selectedRun.status) ? "等待版本号 MR 自动处理" : "正在等待 resident 包状态",
    };
    state.residentPackageRefreshedAt = null;
    renderResidentPackage();
  }
}

function selectedResidentRun() {
  const runs = nonHotfixReleaseRuns();
  const selected = runs.find((run) => run.id === state.selectedScheduleRunId && run.tag_name);
  const run = selected || runs.find((item) => item.tag_name) || null;
  state.selectedScheduleRunId = run?.id || null;
  return run;
}

function selectResidentRun(runId) {
  const run = nonHotfixReleaseRuns().find((item) => item.id === runId && item.tag_name);
  if (!run) return;
  state.selectedScheduleRunId = run.id;
  renderScheduleRuns();
  watchResidentPackage(run.tag_name);
}

function renderVersionMerge(run) {
  const versionMerge = run?.version_merge;
  const mergeStatus = String(run?.status || "");
  const hasMergeState = versionMerge || ["merging_version_mr", "waiting_version_mr_retry", "auto_merge_failed", "waiting_version_mr"].includes(mergeStatus);
  if (!hasMergeState) return "";
  if (!versionMerge) return `<div class="meta">版本号 MR 信息暂不可用</div>`;
  const mergeLabel = versionMerge.iid ? `MR !${versionMerge.iid}` : "版本号 MR";
  const mergeUrl = safeUrl(versionMerge.web_url);
  const mergeIsPending = ["merging_version_mr", "waiting_version_mr_retry", "auto_merge_failed", "waiting_version_mr"].includes(mergeStatus);
  const mergeCompleted = String(versionMerge.state || "").toLowerCase() === "merged" && !mergeIsPending;
  const statusText = mergeCompleted ? "版本号 MR 已自动合入" : releaseRunStatusText(mergeStatus);
  const attemptText = mergeIsPending && Number.isFinite(Number(versionMerge.attempt_count)) ? ` · 已尝试 ${Number(versionMerge.attempt_count)} 次` : "";
  return `
    <div class="version-merge-meta">
      ${mergeUrl ? `<a href="${escapeHtml(mergeUrl)}" target="_blank" rel="noreferrer">${escapeHtml(mergeLabel)}</a>` : `<span>${escapeHtml(mergeLabel)}</span>`}
      <span class="meta">${escapeHtml(statusText)}${escapeHtml(attemptText)}</span>
      ${versionMerge.last_error ? `<div class="schedule-preview-error">${escapeHtml(versionMerge.last_error)}</div>` : ""}
      ${mergeStatus === "auto_merge_failed" ? `<button class="secondary small" type="button" data-retry-version-merge="${escapeHtml(run.id)}">重试自动合并</button>` : ""}
    </div>
  `;
}

function timeFromCron(cron) {
  const parts = String(cron || "0 16 * * *").split(/\s+/);
  const minute = String(parts[0] || "0").padStart(2, "0");
  const hour = String(parts[1] || "16").padStart(2, "0");
  return `${hour}:${minute}`;
}

function cronFromTime(value) {
  const [hour = "16", minute = "0"] = String(value || "16:00").split(":");
  return `${Number(minute)} ${Number(hour)} * * *`;
}

function fillScheduleForm(schedule = null) {
  const form = $("#scheduleForm");
  if (!form) return;
  const next = schedule || {
    id: `simos-resident-${Date.now()}`,
    enabled: true,
    name: "SimOS resident 自动构建",
    timezone: "Asia/Shanghai",
    daily_time: "16:00",
    source_ref_strategy: "fixed_ref",
    default_ref: "fix",
    feature_fallback_ref: "release",
    config_ref: "",
    config_matrix_enabled: true,
    config_matrix: [
      { config_ref: "SIMBOT_R6_A", label: "360", enabled: true },
      { config_ref: "SIMBOT_R6_B", label: "360s", enabled: true },
    ],
    version_source: "simos_version_info",
    manual_version_number: "",
    version_prefix_mode: "auto",
    manual_version_prefix: "V",
    cloud_category: "车机/CI自动构建",
    ota_target_envs: [],
    build_sim_package: false,
    sim_test_target: "both",
    sim_test_note: "",
  };
  Object.entries(next).forEach(([key, value]) => {
    const field = form.elements[key];
    if (!field) return;
    if (field.type === "checkbox") {
      field.checked = Boolean(value);
    } else if (field.multiple) {
      const selected = new Set(Array.isArray(value) ? value : []);
      Array.from(field.options).forEach((option) => {
        option.selected = selected.has(option.value);
      });
    } else {
      field.value = value ?? "";
    }
  });
  const enabledMatrix = new Set(
    (next.config_matrix || [])
      .filter((item) => item.enabled !== false)
      .map((item) => `${item.config_ref}:${item.label}`),
  );
  form.querySelectorAll('input[name="config_matrix"]').forEach((input) => {
    input.checked = enabledMatrix.size ? enabledMatrix.has(input.value) : input.checked;
  });
  form.elements.daily_time.value = next.daily_time || timeFromCron(next.cron || "0 16 * * *");
  renderConfigBranchOptions();
  renderSchedulePreviewFromForm();
  syncConfigMatrixControls();
  syncSimPackageControls();
}

function scheduleFormBody() {
  const body = formValues($("#scheduleForm"));
  body.daily_time = body.daily_time || timeFromCron(body.cron || "0 16 * * *");
  delete body.dependency_ref;
  return body;
}

function renderConfigBranchOptions() {
  const options = ['<option value="">请选择 config 分支</option>'].concat(
    state.configBranches.map((branch) => `<option value="${escapeHtml(branch.name)}">${escapeHtml(branch.name)}</option>`),
  );
  document.querySelectorAll('select[data-config-ref-select]').forEach((select) => {
    const previous = select.value;
    select.innerHTML = options.join("");
    if (previous && state.configBranches.some((branch) => branch.name === previous)) {
      select.value = previous;
    }
  });
}

function syncConfigMatrixControls() {
  document.querySelectorAll("[data-config-matrix-toggle]").forEach((toggle) => {
    const form = toggle.closest("form");
    if (!form) return;
    const matrix = form.querySelector("[data-config-matrix]");
    const single = form.querySelector("[data-config-single]");
    const enabled = toggle.checked;
    if (matrix) matrix.classList.toggle("hidden", !enabled);
    if (single) single.classList.toggle("hidden", enabled);
  });
}

function versionPrefixLabel(schedule) {
  if (schedule.version_prefix_mode === "manual") return `手动 ${schedule.manual_version_prefix || "V"}`;
  return "自动 V/F";
}

function configMatrixLabel(value) {
  const matrix = value.config_matrix || [];
  if (Array.isArray(matrix) && matrix.length) {
    const enabled = matrix.filter((item) => item.enabled !== false);
    return enabled.map((item) => `${item.config_ref}/${item.label}`).join(", ") || "未选择";
  }
  return value.config_ref || "未选择";
}

function releaseRunStatusText(status) {
  const value = String(status || "");
  return {
    planned: "已计划",
    precheck_failed: "预检失败",
    waiting_version_mr: "等待 MR",
    merging_version_mr: "正在自动合并版本号 MR",
    waiting_version_mr_retry: "等待版本号 MR 重试",
    auto_merge_failed: "版本号 MR 自动合并失败",
    tagging: "打 Tag",
    building: "构建中",
    published: "已发布",
    failed: "失败",
    canceled: "已取消",
  }[value] || value || "-";
}

function releaseRunStatusClass(status) {
  const value = String(status || "");
  if (["published"].includes(value)) return "badge ok";
  if (["failed", "precheck_failed", "canceled", "auto_merge_failed"].includes(value)) return "badge error";
  return "badge muted";
}

function sourceRefSlug(ref) {
  return String(ref || "fix").replaceAll("/", "-");
}

function previewVersionPrefix(ref, mode, manualPrefix) {
  if (mode === "manual") return manualPrefix || "V";
  if (ref === "release") return "F";
  return "V";
}

function renderSchedulePreviewFromForm() {
  const form = $("#scheduleForm");
  const preview = $("#scheduleTagPreview");
  if (!form || !preview) return;
  const body = scheduleFormBody();
  const ref = body.default_ref || "fix";
  const prefix = previewVersionPrefix(ref, body.version_prefix_mode, body.manual_version_prefix);
  const versionNumber = body.manual_version_number || "版本号";
  const configRef = configMatrixLabel(body);
  preview.textContent = `${sourceRefSlug(ref)}_${prefix}${versionNumber}_${new Date().toISOString().slice(0, 16).replace(/[-T:]/g, "").slice(0, 12)} · config:${configRef}`;
}

function overviewRepositoryFilterId() {
  return $("#overviewRepositoryFilter")?.value || "";
}

function filterOverviewByRepository(items) {
  const repositoryId = overviewRepositoryFilterId();
  return repositoryId ? items.filter((item) => item.repository_id === repositoryId) : items;
}

function renderOverviewRepositoryFilter() {
  const select = $("#overviewRepositoryFilter");
  if (!select) return;
  const previous = select.value;
  const repositories = businessRepositories();
  select.innerHTML = [
    '<option value="">全部仓库</option>',
    ...repositories.map((repo) => `<option value="${escapeHtml(repo.id)}">${escapeHtml(repo.name)}</option>`),
  ].join("");
  select.value = repositories.some((repo) => repo.id === previous) ? previous : "";
}

function overviewCount(current, total) {
  return current === total ? String(total) : `${current}/${total}`;
}

function renderBranches() {
  const kind = $("#branchTypeFilter")?.value || "all";
  const repositoryBranches = filterOverviewByRepository(state.branches);
  const branches = kind === "all" ? repositoryBranches : repositoryBranches.filter((branch) => branch.kind === kind);
  $("#branchCount").textContent = overviewCount(branches.length, state.branches.length);
  $("#branchesBody").innerHTML =
    branches
      .map(
        (branch) => `
          <tr>
            <td><code>${escapeHtml(branch.repository_name || branch.repository_id || "-")}</code></td>
            <td>${branch.web_url ? `<a href="${escapeHtml(branch.web_url)}" target="_blank"><code>${escapeHtml(branch.name)}</code></a>` : `<code>${escapeHtml(branch.name)}</code>`}</td>
            <td><span class="pill">${escapeHtml(branch.kind)}</span></td>
            <td>${branch.protected ? "是" : "否"}</td>
            <td><code>${escapeHtml(branch.commit_id || "")}</code> ${escapeHtml(branch.commit_title || "")}</td>
          </tr>
        `,
      )
      .join("") || `<tr><td colspan="5">暂无分支或未读取到数据</td></tr>`;
}

function renderTags() {
  const tags = filterOverviewByRepository(state.tags);
  $("#tagCount").textContent = overviewCount(tags.length, state.tags.length);
  $("#tagList").innerHTML =
    tags
      .slice(0, 30)
      .map(
        (tag) => `
          <li>
            <strong>${escapeHtml(tag.name)}</strong> <span class="meta">${escapeHtml(tag.repository_name || tag.repository_id || "-")}</span>
            <div class="meta"><code>${escapeHtml(tag.commit_id || tag.target || "")}</code> ${escapeHtml(tag.commit_title || "")}</div>
          </li>
        `,
      )
      .join("") || "<li>暂无 Tag</li>";
}

function renderSelectOptions() {
  renderRepositorySelectors();
  refreshOperationRefs().catch((error) => appendLog("刷新操作来源失败", error.message));
  fillCloudCategoryOptions();
  renderTagDeleteOptions().catch((error) => appendLog("刷新可删除 Tag 失败", error.message));
  syncTagUpdateVersionControl();
  syncConfigMatrixControls();
  refreshFeaturePackagePreview().catch((error) => setText("#featurePackageVersionPreview", error.message));
}

async function refreshFeaturePackagePreview() {
  const form = $("#featurePackageForm");
  const preview = $("#featurePackageVersionPreview");
  const ref = form?.elements.ref?.value || "";
  const repositoryIds = selectedRepositoryIds("#featurePackageForm");
  if (!form || !preview || !ref || !repositoryIds.length) {
    if (preview) preview.textContent = "选择 Feature 分支后计算";
    return;
  }
  const params = new URLSearchParams({
    ref,
    baseline_ref: form.elements.baseline_ref?.value || "",
    cloud_category: form.elements.cloud_category?.value || "",
    repository_ids: repositoryIds.join(","),
  });
  const result = await api(`/api/feature-package/preview?${params}`);
  preview.textContent = result.ok ? result.version : result.error || "无法计算版本";
}

function businessRepositories() {
  return state.repositories.filter((repo) => repo.enabled && repo.id !== "config" && repo.id !== "gitops-workbench");
}

function featurePackageRepositories() {
  return state.repositories.filter((repo) => repo.enabled && repo.id !== "gitops-workbench");
}

function renderRepositorySelectors() {
  const mappings = ["release", "feature", "featurePackage", "bugfix", "tag", "tagDelete"];
  const repositories = businessRepositories();
  mappings.forEach((name) => {
    const root = $(`#${name}Repositories`);
    if (!root) return;
    const selected = Array.from(root.querySelectorAll('input[name="repository_ids"]:checked')).map((input) => input.value);
    const available = ["feature", "featurePackage"].includes(name) ? featurePackageRepositories() : repositories;
    root.innerHTML = available.map((repo) => `<label><input type="checkbox" name="repository_ids" value="${escapeHtml(repo.id)}" ${selected.includes(repo.id) ? "checked" : ""} /> ${escapeHtml(repo.name)}</label>`).join("") || "<span class=\"meta\">暂无可操作仓库</span>";
  });
}

function selectedRepositoryIds(formSelector) {
  return Array.from($(formSelector)?.querySelectorAll('input[name="repository_ids"]:checked') || []).map((input) => input.value);
}

async function refreshOperationRefs() {
  const mappings = [
    ["#releaseForm", "#releaseRef", "refs", ""],
    ["#featureForm", "#featureRef", "feature_sources", "release"],
    ["#featurePackageForm", "#featurePackageRef", "feature_branches", ""],
    ["#bugfixForm", "#bugfixRef", "refs", "release"],
    ["#tagForm", "#tagRef", "branches", ""],
  ];
  await Promise.all(mappings.map(async ([formSelector, selectSelector, key, preferred]) => {
    const ids = selectedRepositoryIds(formSelector);
    if (!ids.length) {
      fillSelect(selectSelector, []);
      return;
    }
    const data = await api(`/api/common-refs?repository_ids=${encodeURIComponent(ids.join(","))}`);
    fillSelect(selectSelector, (data[key] || []).map((item) => item.name).sort((a, b) => a.localeCompare(b)), preferred);
  }));
}

function fillCloudCategoryOptions() {
  const categories = state.config?.package_cloud_categories || [];
  const defaultCategory = state.config?.default_package_cloud_category || "";
  ["#featurePackageCloudCategory", "#tagCloudCategory", ".cloud-category-select"].forEach((selector) => {
    document.querySelectorAll(selector).forEach((select) => {
      const previous = select.value;
      select.innerHTML = categories.map((category) => `<option value="${escapeHtml(category)}">${escapeHtml(category)}</option>`).join("");
      select.value = categories.includes(previous) ? previous : defaultCategory;
    });
  });
}

function fillMultiSelect(selector, values) {
  const select = $(selector);
  if (!select) return;
  const previous = Array.from(select.selectedOptions).map((option) => option.value);
  if (!values.length) {
    select.innerHTML = "<option value=\"\" disabled>暂无可选 Tag</option>";
    select.disabled = true;
    return;
  }
  const open = "<option value=\"";
  const mid = '">';
  const close = "</option>";
  select.innerHTML = values.map((value) => open + escapeHtml(value) + mid + escapeHtml(value) + close).join("");
  const nextSelected = previous.filter((value) => values.includes(value));
  Array.from(select.options).forEach((option) => {
    option.selected = nextSelected.includes(option.value);
  });
  select.disabled = false;
}

async function renderTagDeleteOptions() {
  const deleteIds = selectedRepositoryIds("#tagDeleteForm");
  const deleteHint = $("#tagDeleteHint");
  if (!deleteIds.length) {
    fillMultiSelect("#tagDeleteSelect", []);
    if (deleteHint) deleteHint.textContent = "至少选择一个仓库后显示共同 Tag。";
  } else {
    const data = await api(`/api/common-refs?repository_ids=${encodeURIComponent(deleteIds.join(","))}`);
    const deleteOptions = (data.tags || []).map((item) => item.name).sort((a, b) => a.localeCompare(b));
    fillMultiSelect("#tagDeleteSelect", deleteOptions);
    if (deleteHint) deleteHint.textContent = `显示所选仓库共有 Tag，共 ${deleteOptions.length} 个。`;
  }

  const simosRepo = simosRepository();
  const simosPanel = $("#simosTagPanel");
  simosPanel?.classList.toggle("hidden", !simosRepo);
  if (!simosRepo) {
    return;
  }
  const simosOptions = state.simosTags.map((item) => item.name).sort((a, b) => a.localeCompare(b));
  fillMultiSelect("#simosTagDeleteSelect", simosOptions);
  const simosHint = $("#simosTagHint");
  if (simosHint) {
    simosHint.textContent = `显示 simos 主库 Tag，共 ${simosOptions.length} 个`;
  }
}

function syncTagUpdateVersionControl() {
  const form = $("#tagForm");
  if (!form?.elements.update_version) return;
  const checkbox = form.elements.update_version;
  const baseField = $("#tagBaseVersionField");
  const baseInput = form.elements.base_version;
  const enabled = selectedRepositoryIds("#tagForm").length === businessRepositories().length && businessRepositories().length > 0;
  checkbox.disabled = !enabled;
  checkbox.title = enabled ? "" : "仅在选择全部启用业务仓库时可用";
  checkbox.closest(".checkline")?.classList.toggle("disabled", !enabled);
  if (!enabled) {
    checkbox.checked = false;
  }
  const showBaseVersion = enabled && checkbox.checked;
  baseField?.classList.toggle("hidden", !showBaseVersion);
  if (baseInput) {
    baseInput.disabled = !showBaseVersion;
  }
}

function fillSelect(selector, values, preferred = "") {
  const select = $(selector);
  if (!select) return;
  const previous = select.value;
  select.innerHTML =
    values.map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`).join("") ||
    `<option value="">暂无可选项</option>`;
  if (values.includes(previous)) {
    select.value = previous;
  } else if (preferred && values.includes(preferred)) {
    select.value = preferred;
  } else if (values.length) {
    // Explicitly select the first real option after a refresh. Relying on the
    // browser's implicit selection can leave a re-rendered select with an
    // empty value, which then submits an invalid Feature source ref.
    select.value = values[0];
  }
}

async function refreshAll() {
  const config = await api("/api/config");
  state.config = config;
  state.repositories = config.repositories || [];
  renderSession();
  renderRepositories();
  renderConfig();

  const search = $("#branchSearch").value.trim();
  const params = new URLSearchParams();
  if (search) params.set("search", search);
  const simosRepo = simosRepository();
  const configRepo = configRepository();
  const [branches, tags, commonRefs, simosTags, schedules, configBranches, previews, featureRuns, hotfixOverview, accounts, simTasks] = await Promise.all([
    api(`/api/branches?${params}`),
    api(`/api/tags?${params}`),
    api("/api/common-refs").catch((error) => {
      appendLog("刷新公共来源失败", error.message);
      return null;
    }),
    simosRepo
      ? api(`/api/repositories/${encodeURIComponent(simosRepo.id)}/tags`).catch((error) => {
          appendLog("刷新 simos Tag 失败", error.message);
          return null;
        })
      : Promise.resolve(null),
    api("/api/release-tasks").catch((error) => {
      appendLog("刷新自动任务失败", error.message);
      return null;
    }),
    configRepo
      ? api(`/api/branches?repository_id=${encodeURIComponent(configRepo.id)}`).catch((error) => {
          appendLog("刷新 config 分支失败", error.message);
          return null;
        })
      : Promise.resolve(null),
    api("/api/release-task-previews").catch((error) => {
      appendLog("刷新下次发布预览失败", error.message);
      return null;
    }),
    api("/api/feature-package/runs").catch((error) => {
      appendLog("刷新 Feature 构建记录失败", error.message);
      return null;
    }),
    state.session?.role === "admin"
      ? api("/api/hotfix/overview").catch((error) => {
          appendLog("刷新 Hotfix 数据失败", error.message);
          return null;
        })
      : Promise.resolve(null),
    state.session?.role === "admin"
      ? api("/api/accounts").catch((error) => {
          appendLog("刷新账号列表失败", error.message);
          return null;
        })
      : Promise.resolve(null),
    state.session?.role === "admin" && state.config?.sim_package_enabled !== false
      ? api("/api/sim-test-tasks").catch((error) => {
          appendLog("刷新自动化测试任务失败", error.message);
          return null;
        })
      : Promise.resolve(null),
  ]);
  state.branches = branches.branches || [];
  state.tags = tags.tags || [];
  state.simosTags = simosTags?.tags || [];
  state.commonRefs = commonRefs;
  state.schedules = schedules?.tasks || schedules?.schedules || [];
  state.scheduleRuns = schedules?.runs || [];
  state.featurePackageRuns = featureRuns?.runs || [];
  state.hotfixBaseTags = hotfixOverview?.base_tags || [];
  state.hotfixBranches = hotfixOverview?.branches || [];
  state.hotfixRuns = hotfixOverview?.runs || [];
  state.accounts = accounts?.accounts || [];
  state.simTestTasks = simTasks?.tasks || [];
  applySchedulePreviews(previews);
  state.configBranches = configBranches?.branches || [];
  renderConfigBranchOptions();
  renderOverviewRepositoryFilter();
  renderSelectOptions();
  renderBranches();
  renderTags();
  renderSchedules();
  renderFeaturePackageRuns();
  fillHotfixOptions();
  renderHotfixRuns();
  scheduleHotfixPoll();
  renderAccounts();
  fillSimTestTagOptions();
  renderSimTestTasks();
}

async function refreshWorkspace() {
  const button = $("#refreshBtn");
  const previousText = button?.textContent || "刷新";
  if (button) {
    button.disabled = true;
    button.textContent = "刷新中";
  }
  try {
    await refreshAll();
    if (state.residentPackage?.tag && $("#schedules")?.classList.contains("active-view")) {
      await fetchResidentPackage(state.residentPackage.tag);
    }
    appendLog("刷新完成", {
      view: document.querySelector(".view.active-view")?.id || "",
      repositories: businessRepositories().map((repo) => repo.id),
      schedules: state.schedules.length,
      branches: state.branches.length,
      tags: state.tags.length,
    });
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = previousText;
    }
  }
}

async function loadSession() {
  const data = await api("/api/session");
  state.session = data.session;
  renderSession();
  if (state.session) {
    await refreshAll().catch((error) => appendLog("刷新失败", error.message));
  }
}

async function handleOperation(title, path, form) {
  const body = operationBody(form);
  const result = await postJson(path, body);
  appendLog(title, summarizeOperationResult(result));
  if (path === "/api/tags/create") {
    handleTagOperationResult(body, result);
  }
  await refreshAll();
}

function handleTagOperationResult(body, result) {
  if (result?.phase === "waiting_version_mr" && result.merge_request) {
    const nextBody = {
      ...body,
      tag_name: result.tag_name || body.tag_name,
      base_version: result.version_update?.base_version || body.base_version,
      version_update_branch: result.version_update?.branch,
    };
    if (result.version_update?.base_version) {
      state.config = state.config || {};
      state.config.version_update = { ...(state.config.version_update || {}), base_version: result.version_update.base_version };
    }
    state.pendingVersionTag = {
      body: nextBody,
      mergeRequest: result.merge_request,
      startedAt: Date.now(),
    };
    renderPendingVersionTag();
    appendLog("等待版本号 MR 合并", {
      merge_request: result.merge_request.web_url || result.merge_request,
      source_branch: result.version_update?.branch,
      next: "MR 合并后将自动继续创建 Tag",
    });
    $("#logOutput").dataset.pendingTag = JSON.stringify(nextBody);
    scheduleVersionTagPoll();
    return;
  }
  if (result?.phase === "version_update_aborted" || result?.terminated) {
    const mergeRequest = result.merge_request || state.pendingVersionTag?.mergeRequest;
    clearVersionTagPoll();
    appendLog("已终止发版或打 Tag 流程", {
      reason: result.message || "版本号更新 MR 已关闭",
      merge_request: mergeRequest?.web_url || mergeRequest || "",
    });
    return;
  }
  if (result?.ok && state.pendingVersionTag) {
    clearVersionTagPoll();
    appendLog("版本号 MR 已合并", "已继续完成 Tag 创建");
  }
}

function renderPendingVersionTag() {
  const panel = $("#pendingVersionTag");
  if (!panel) return;
  const pending = state.pendingVersionTag;
  panel.classList.toggle("hidden", !pending);
  if (!pending) return;

  const mergeRequest = pending.mergeRequest || {};
  const webUrl = typeof mergeRequest === "object" ? mergeRequest.web_url || "" : "";
  const stateText = typeof mergeRequest === "object" ? mergeRequest.state || "opened" : "opened";
  $("#pendingVersionTagMeta").textContent = `${pending.body.tag_name || "待创建 Tag"} · ${pending.body.version_update_branch || "版本更新分支"} · MR ${stateText}`;
  const link = $("#pendingVersionTagLink");
  link.classList.toggle("hidden", !webUrl);
  link.href = webUrl || "#";
}

function abortPendingVersionTag() {
  const pending = state.pendingVersionTag;
  if (!pending) return;
  const mergeRequest = pending.mergeRequest || {};
  clearVersionTagPoll();
  appendLog("已终止发版或打 Tag 流程", {
    tag_name: pending.body.tag_name,
    merge_request: mergeRequest.web_url || mergeRequest,
    note: "已停止自动检查版本号 MR，不会继续自动创建 Tag",
  });
}

function scheduleVersionTagPoll() {
  if (state.pendingVersionTimer) {
    clearTimeout(state.pendingVersionTimer);
  }
  state.pendingVersionTimer = setTimeout(pollPendingVersionTag, 8000);
}

function clearVersionTagPoll() {
  if (state.pendingVersionTimer) {
    clearTimeout(state.pendingVersionTimer);
  }
  state.pendingVersionTimer = null;
  state.pendingVersionTag = null;
  delete $("#logOutput").dataset.pendingTag;
  renderPendingVersionTag();
}

async function pollPendingVersionTag() {
  const pending = state.pendingVersionTag;
  if (!pending) return;
  try {
    const result = await postJson("/api/tags/create", pending.body);
    appendLog("检查版本号 MR 状态", summarizeOperationResult(result));
    if (result?.phase === "waiting_version_mr") {
      state.pendingVersionTag.mergeRequest = result.merge_request || pending.mergeRequest;
      renderPendingVersionTag();
      scheduleVersionTagPoll();
      return;
    }
    handleTagOperationResult(pending.body, result);
    await refreshAll();
  } catch (error) {
    appendLog("检查版本号 MR 状态失败", error.message);
    scheduleVersionTagPoll();
  }
}

function summarizeOperationResult(result) {
  if (!result || !Array.isArray(result.results)) return result;
  return {
    ok: result.ok,
    operation: result.operation,
    phase: result.phase,
    precheck: result.precheck?.map((item) => ({
      repository: item.repository?.id,
      ok: item.ok,
      error: item.error,
      context: item.context,
    })),
    results: result.results.map((item) => ({
      repository: item.repository?.id,
      ok: item.ok,
      error: item.error,
      result: item.result,
    })),
    blocked: result.blocked,
    terminated: result.terminated,
    error: result.error,
    message: result.message,
    tag_name: result.tag_name,
    version_update: result.version_update,
    merge_request: result.merge_request,
  };
}

function fillRepositoryForm(repo) {
  const form = $("#repositoryForm");
  form.elements.id.value = repo?.id || "";
  form.elements.id.readOnly = Boolean(repo);
  form.elements.name.value = repo?.name || "";
  form.elements.base_url.value = repo?.base_url || "https://www.chancee-shanghai.cn:9900";
  form.elements.project.value = repo?.project || "";
  form.elements.submodule_path.value = repo?.submodule_path || "";
  form.elements.revision_bit.value = repo?.revision_bit || "";
  form.elements.default_ref.value = repo?.default_ref || "main";
  form.elements.token_env.value = repo?.token_env || "GITLAB_TOKEN";
  form.elements.enabled.checked = repo ? Boolean(repo.enabled) : true;
  form.elements.ssl_verify.checked = repo ? Boolean(repo.ssl_verify) : true;
}

async function saveRepository(form) {
  const body = formValues(form);
  const exists = state.repositories.some((repo) => repo.id === body.id);
  const path = exists ? `/api/repositories/${encodeURIComponent(body.id)}` : "/api/repositories";
  const method = exists ? "PUT" : "POST";
  const result = await api(path, { method, body: JSON.stringify(body) });
  appendLog(exists ? "编辑仓库" : "添加仓库", result);
  await refreshAll();
  fillRepositoryForm(null);
}

async function saveSchedule(form) {
  const body = scheduleFormBody();
  const path = `/api/release-tasks/${encodeURIComponent(body.id)}`;
  const result = await api(path, { method: "PUT", body: JSON.stringify(body) });
  appendLog("保存自动任务", result);
  state.schedules = result.tasks || result.schedules || state.schedules;
  state.scheduleRuns = result.runs || state.scheduleRuns;
  await refreshSchedulePreviews();
  renderSchedules();
  return result;
}

async function refreshSchedules() {
  const [data, previews] = await Promise.all([
    api("/api/release-tasks"),
    api("/api/release-task-previews").catch((error) => {
      appendLog("刷新下次发布预览失败", error.message);
      return null;
    }),
  ]);
  state.schedules = data.tasks || data.schedules || [];
  state.scheduleRuns = data.runs || [];
  applySchedulePreviews(previews);
  renderSchedules();
  const selectedRun = selectedResidentRun();
  if (isSchedulesViewActive() && selectedRun?.tag_name) {
    await fetchResidentPackage(selectedRun.tag_name);
  }
}

function applySchedulePreviews(data) {
  const previews = Array.isArray(data?.previews) ? data.previews : [];
  state.schedulePreviews = Object.fromEntries(previews.filter((preview) => preview?.task_id).map((preview) => [preview.task_id, preview]));
}

async function refreshSchedulePreviews() {
  try {
    applySchedulePreviews(await api("/api/release-task-previews"));
  } catch (error) {
    appendLog("刷新下次发布预览失败", error.message);
  }
}

async function dryRunSchedule() {
  const schedule = scheduleFormBody();
  await saveSchedule($("#scheduleForm"));
  const result = await postJson(`/api/release-tasks/${encodeURIComponent(schedule.id)}/dry-run`, {});
  $("#schedulePreview").textContent = JSON.stringify(result.plan || result, null, 2);
  renderComponentResolutions(result.plan?.component_resolutions);
  if (result?.plan?.tag_name) {
    $("#scheduleTagPreview").textContent = result.plan.tag_name;
  }
  appendLog("自动任务试运行", result);
}

async function deleteSchedule(scheduleId) {
  if (!confirm(`确认删除自动任务 ${scheduleId}？`)) return;
  const result = await api(`/api/release-tasks/${encodeURIComponent(scheduleId)}`, { method: "DELETE" });
  appendLog("删除自动任务", result);
  state.schedules = result.tasks || result.schedules || [];
  state.scheduleRuns = result.runs || [];
  const currentId = $("#scheduleForm")?.elements.id?.value || "";
  if (currentId === scheduleId) {
    fillScheduleForm(state.schedules[0] || null);
  }
  renderSchedules();
}

async function runManualRelease(form) {
  const body = formValues(form);
  delete body.dependency_ref;
  const result = await postJson("/api/release-runs/manual", body);
  $("#schedulePreview").textContent = JSON.stringify(result.run || result, null, 2);
  renderComponentResolutions(result.plan?.component_resolutions || result.run?.component_resolutions);
  appendLog("手动完整发版构建", result);
  await refreshSchedules();
  if (result?.run?.tag_name) {
    watchResidentPackage(result.run.tag_name);
  }
}

async function refreshManualReleasePreview() {
  const form = $("#manualReleaseForm");
  const preview = $("#manualReleaseVersionPreview");
  if (!form || !preview) return;
  const body = formValues(form);
  if (!body.source_ref) {
    preview.textContent = "选择来源分支后计算";
    return;
  }
  const params = new URLSearchParams({
    source_ref: body.source_ref,
    feature_fallback_ref: body.feature_fallback_ref || "release",
    version_prefix_mode: body.version_prefix_mode || "auto",
    manual_version_prefix: body.manual_version_prefix || "V",
    force_week_bump: String(Boolean(form.elements.force_week_bump?.checked)),
  });
  const button = $("#manualReleaseCalculateBtn");
  const previousText = button?.textContent || "计算版本";
  if (button) {
    button.disabled = true;
    button.textContent = "计算中…";
  }
  preview.classList.add("is-loading");
  try {
    const result = await api(`/api/release-runs/manual-preview?${params}`);
    preview.textContent = result.ok && result.current_version && result.version && result.tag_name
      ? `${result.current_version} → ${result.version} · ${result.tag_name}`
      : result.error || "计算结果不完整，请检查来源分支后重试";
  } catch (error) {
    preview.textContent = error.message;
  } finally {
    preview.classList.remove("is-loading");
    if (button) {
      button.disabled = false;
      button.textContent = previousText;
    }
  }
}

function markManualReleasePreviewDirty() {
  const preview = $("#manualReleaseVersionPreview");
  if (preview) preview.textContent = "输入已变更，待点击“计算版本”";
}

function hotfixVersionFromTag(tagName) {
  const match = String(tagName || "").match(/_([VvFfTt]?\d+(?:\.\d+)+)_\d{12}$/);
  return match ? match[1] : "";
}

function formatHotfixTagTime(stamp) {
  const value = String(stamp || "");
  if (!/^\d{12}$/.test(value)) return value;
  return `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6, 8)} ${value.slice(8, 10)}:${value.slice(10, 12)}`;
}

function updateHotfixBranchPreview() {
  const preview = $("#hotfixBranchPreview");
  if (!preview) return;
  const form = $("#hotfixBranchForm");
  const baseTag = form?.elements.base_tag?.value || "";
  const description = String(form?.elements.description?.value || "").trim();
  const version = hotfixVersionFromTag(baseTag);
  preview.textContent = version && description ? `hotfix/${version}_${description}` : "选择基线 Tag 并填写描述后生成";
}

function fillHotfixOptions() {
  const tagSelect = $("#hotfixBaseTag");
  if (tagSelect) {
    const previous = tagSelect.value;
    tagSelect.innerHTML =
      state.hotfixBaseTags
        .map(
          (item) =>
            `<option value="${escapeHtml(item.name)}">${escapeHtml(
              `${item.name}（${item.version} · ${formatHotfixTagTime(item.stamp)}）`,
            )}</option>`,
        )
        .join("") || '<option value="">暂无共有的发版 Tag</option>';
    if (state.hotfixBaseTags.some((item) => item.name === previous)) tagSelect.value = previous;
  }
  const branchSelect = $("#hotfixBranchSelect");
  if (branchSelect) {
    const previous = branchSelect.value;
    branchSelect.innerHTML =
      state.hotfixBranches
        .map((item) => `<option value="${escapeHtml(item.name)}">${escapeHtml(item.name)}</option>`)
        .join("") || '<option value="">暂无 Hotfix 分支</option>';
    if (state.hotfixBranches.some((item) => item.name === previous)) branchSelect.value = previous;
  }
  updateHotfixBranchPreview();
}

function renderHotfixRuns() {
  const body = $("#hotfixRunsBody");
  if (!body) return;
  const runs = state.hotfixRuns || [];
  body.innerHTML =
    runs
      .map((run) => {
        const pipelineUrl = safeUrl(run.pipeline_url || "");
        const pipeline = pipelineUrl
          ? `<a href="${escapeHtml(pipelineUrl)}" target="_blank" rel="noreferrer">Pipeline</a>`
          : "";
        return `<tr>
          <td><span class="${releaseRunStatusClass(run.status)}">${escapeHtml(releaseRunStatusText(run.status))}</span></td>
          <td><code>${escapeHtml(run.release_version || run.version || "-")}</code></td>
          <td><code>${escapeHtml(run.tag_name || "-")}</code>${pipeline ? `<div class="meta">${pipeline}</div>` : ""}</td>
          <td><code>${escapeHtml(run.hotfix_base_tag || "-")}</code></td>
          <td><code>${escapeHtml(run.source_ref || "-")}</code></td>
          <td><code>${escapeHtml(run.cloud_dir || run.error || "-")}</code>${renderVersionMerge(run)}</td>
          <td><button class="danger small" type="button" data-delete-hotfix-run="${escapeHtml(run.id || "")}">删除</button></td>
        </tr>`;
      })
      .join("") || '<tr><td colspan="7">暂无 Hotfix 出包记录</td></tr>';
}

function hotfixRunActive(run) {
  return ["planned", "queued", "tagging", "building", "waiting_version_mr", "waiting_version_mr_retry", "merging_version_mr"].includes(
    String(run?.status || ""),
  );
}

function clearHotfixPoll() {
  if (state.hotfixPollTimer) {
    clearTimeout(state.hotfixPollTimer);
    state.hotfixPollTimer = null;
  }
}

function isHotfixViewActive() {
  return Boolean(state.session && $("#hotfix")?.classList.contains("active-view"));
}

function scheduleHotfixPoll() {
  clearHotfixPoll();
  if (!isHotfixViewActive() || !state.hotfixRuns.some(hotfixRunActive)) return;
  state.hotfixPollTimer = setTimeout(() => {
    refreshHotfix().catch((error) => appendLog("刷新 Hotfix 记录失败", error.message));
  }, 10000);
}

async function refreshHotfix() {
  const result = await api("/api/hotfix/overview");
  state.hotfixBaseTags = result.base_tags || [];
  state.hotfixBranches = result.branches || [];
  state.hotfixRuns = result.runs || [];
  fillHotfixOptions();
  renderHotfixRuns();
  scheduleHotfixPoll();
}

async function createHotfixBranch(form) {
  const body = formValues(form);
  const button = $("#createHotfixBranchBtn");
  const resultBox = $("#hotfixBranchResult");
  const previousText = button?.textContent || "创建 Hotfix 分支";
  if (button) {
    button.disabled = true;
    button.textContent = "创建中…";
  }
  try {
    const result = await postJson("/api/hotfix/branches", body);
    appendLog("创建 Hotfix 分支", result);
    if (resultBox) {
      resultBox.classList.remove("hidden");
      resultBox.className = `sim-create-result ${result.ok ? "ok" : "error"}`;
      const lines = (result.results || []).map((item) => {
        const repo = item.repository?.id || item.repository_id || "-";
        if (!item.ok) return `${repo}：失败 - ${item.error || "未知错误"}`;
        if (item.created) return `${repo}：已创建${item.protected ? "（已保护）" : ""}`;
        if (item.existed) return `${repo}：已存在且与基线 Tag 一致，跳过`;
        return `${repo}：预检通过，因其他仓库失败未创建`;
      });
      resultBox.innerHTML = `<strong>${escapeHtml(result.branch || "")}</strong><div class="meta">${lines
        .map((line) => escapeHtml(line))
        .join("<br>")}</div>`;
    }
    if (result.ok) {
      form.reset();
      updateHotfixBranchPreview();
      await refreshAll();
      const select = $("#hotfixBranchSelect");
      if (select && result.branch) {
        const option = Array.from(select.options).find((item) => item.value === result.branch);
        if (option) select.value = result.branch;
      }
      refreshHotfixPreview().catch((error) => setText("#hotfixVersionPreview", error.message));
    }
  } catch (error) {
    appendLog("创建 Hotfix 分支失败", error.message);
    if (resultBox) {
      resultBox.classList.remove("hidden");
      resultBox.className = "sim-create-result error";
      resultBox.textContent = error.message;
    }
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = previousText;
    }
  }
}

async function refreshHotfixPreview() {
  const form = $("#hotfixReleaseForm");
  const preview = $("#hotfixVersionPreview");
  if (!form || !preview) return null;
  const body = formValues(form);
  if (!body.branch) {
    preview.textContent = "请先选择 Hotfix 分支";
    return null;
  }
  const button = $("#hotfixCalculateBtn");
  const previousText = button?.textContent || "计算版本";
  if (button) {
    button.disabled = true;
    button.textContent = "计算中…";
  }
  try {
    const result = await postJson("/api/hotfix/preview", body);
    preview.textContent = result.ok
      ? `${result.current_version} → ${result.version} · ${result.tag_name} · 基线 ${result.base_tag}`
      : result.error || "无法计算版本";
    return result;
  } catch (error) {
    preview.textContent = error.message;
    return null;
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = previousText;
    }
  }
}

async function runHotfixRelease(form) {
  const body = formValues(form);
  if (!body.branch) {
    appendLog("Hotfix 出包失败", "请先选择 Hotfix 分支");
    return;
  }
  const confirmed = window.confirm(`确认从 ${body.branch} 执行 Hotfix 出包？\n版本号与 Tag 以服务端计算为准。`);
  if (!confirmed) return;
  const button = $("#hotfixReleaseBtn");
  const resultBox = $("#hotfixReleaseResult");
  const previousText = button?.textContent || "Hotfix 出包";
  if (button) {
    button.disabled = true;
    button.textContent = "提交中…";
  }
  try {
    const result = await postJson("/api/hotfix/release", body);
    appendLog("Hotfix 出包", result);
    const run = result.run || {};
    const ok = !["failed", "precheck_failed"].includes(String(run.status || ""));
    if (resultBox) {
      resultBox.classList.remove("hidden");
      resultBox.className = `sim-create-result ${ok ? "ok" : "error"}`;
      resultBox.innerHTML = ok
        ? `已提交 Hotfix 出包：<code>${escapeHtml(run.release_version || run.version || "")}</code> · Tag <code>${escapeHtml(
            run.tag_name || "",
          )}</code>${
            run.pipeline_url
              ? ` · <a href="${escapeHtml(safeUrl(run.pipeline_url))}" target="_blank" rel="noreferrer">打开 Pipeline</a>`
              : ""
          }`
        : `Hotfix 出包失败：${escapeHtml(run.error || result.error || "请查看运行记录")}`;
    }
    await refreshAll();
    document.getElementById("hotfixRunsBody")?.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    appendLog("Hotfix 出包失败", error.message);
    if (resultBox) {
      resultBox.classList.remove("hidden");
      resultBox.className = "sim-create-result error";
      resultBox.textContent = error.message;
    }
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = previousText;
    }
  }
}

async function deleteHotfixRun(runId) {
  if (!confirm(`确认删除 Hotfix 运行记录 ${runId}？此操作不会删除 Tag、流水线、合并请求（MR）或构建产物。`)) return;
  const result = await api(`/api/release-runs/${encodeURIComponent(runId)}`, { method: "DELETE" });
  appendLog("删除 Hotfix 运行记录", result);
  await refreshHotfix();
}

async function rerunExistingTag(form) {
  const body = formValues(form);
  const result = await postJson("/api/release-runs/rerun-tag", body);
  $("#schedulePreview").textContent = JSON.stringify(result.run || result, null, 2);
  appendLog("重跑/刷新已有 Tag 构建", result);
  await refreshSchedules();
  if (result?.run?.tag_name) {
    watchResidentPackage(result.run.tag_name);
  }
}

async function retryVersionMerge(runId) {
  const result = await postJson(`/api/release-runs/${encodeURIComponent(runId)}/retry-version-merge`, {});
  setText("#schedulePreview", JSON.stringify(result.run || result, null, 2));
  appendLog("重试版本号 MR 自动合并", result);
  await refreshSchedules();
  if (result?.run?.tag_name) watchResidentPackage(result.run.tag_name);
}

async function deleteReleaseRun(runId) {
  if (!confirm(`确认删除发版运行记录 ${runId}？此操作不会删除 Tag、流水线、合并请求（MR）或构建产物。`)) return;
  const result = await api(`/api/release-runs/${encodeURIComponent(runId)}`, { method: "DELETE" });
  state.scheduleRuns = result.runs || [];
  appendLog("删除发版运行记录", result);
  renderSchedules();
}

async function clearReleaseRuns() {
  if (!confirm("确认清空全部发版运行记录？此操作不会删除 Tag、流水线、合并请求（MR）或构建产物。")) return;
  const result = await api("/api/release-runs", { method: "DELETE" });
  state.scheduleRuns = result.runs || [];
  appendLog("清空发版运行记录", result);
  renderSchedules();
}

function simStatusText(status) {
  const mapping = {
    queued: "排队",
    building: "构建中",
    packaged: "已出包",
    notified: "已通知",
    running: "测试中",
    passed: "通过",
    failed: "失败",
    timeout: "超时",
    notify_failed: "通知失败",
  };
  return mapping[status] || status || "未知";
}

function simStatusClass(status) {
  if (status === "passed") return "badge ok";
  if (["failed", "timeout", "notify_failed"].includes(status)) return "badge error";
  if (["notified", "running", "packaged"].includes(status)) return "badge";
  return "badge muted";
}

function simTargetText(target) {
  return { sim: "仿真(x86)", vehicle: "实车(arm)", both: "两者" }[target] || target || "两者";
}

function simTagSupportsPackageClient(message) {
  const lines = String(message || "").split(/\r?\n/);
  for (const line of lines) {
    const match = line.trim().match(/^(SIMOS_CONFIG_MATRIX|SIMOS_CONFIG_REFS|SIMOS_CONFIG_REF)\s*[:=]\s*(.+)$/);
    if (!match) continue;
    const value = match[2].trim();
    if (["none", "off", "disabled", "false"].includes(value.toLowerCase())) continue;
    const refs = value.split(",").map((item) => item.trim()).filter(Boolean);
    if (refs.length > 1) return false;
  }
  return true;
}

function simTagVersion(tag) {
  const match = String(tag || "").match(/_([VvFfTt]?\d+(?:\.\d+)+)_\d{12}$/);
  if (!match) return "";
  return /^[VvFfTt]/.test(match[1]) ? match[1].slice(1) : match[1];
}

function fillSimTestTagOptions() {
  const select = $("#simTestTag");
  if (!select) return;
  const search = String($("#simTestTagSearch")?.value || "").trim().toLowerCase();
  const previous = select.value;
  const tags = state.simosTags
    .filter((tag) => RESIDENT_PACKAGE_TAG_RE.test(tag.name || ""))
    .filter((tag) => simTagSupportsPackageClient(tag.message))
    .filter((tag) => !search || String(tag.name || "").toLowerCase().includes(search) || simTagVersion(tag.name).toLowerCase().includes(search));
  select.innerHTML = tags
    .map((tag) => {
      const version = simTagVersion(tag.name);
      const createdAt = tag.created_at || tag.commit_created_at || "";
      const label = `${tag.name}${version ? `（${version}${createdAt ? ` · ${createdAt}` : ""}）` : ""}`;
      return `<option value="${escapeHtml(tag.name)}">${escapeHtml(label)}</option>`;
    })
    .join("") || '<option value="">暂无可用的单配置 Tag</option>';
  if (tags.some((tag) => tag.name === previous)) select.value = previous;
}

function renderSimTaskBadge(run) {
  const taskId = String(run?.sim_task_id || "");
  const task = state.simTestTasks.find((item) => item.id === taskId);
  if (!taskId) return '<span class="meta">-</span>';
  if (!task) return `<span class="badge muted">${escapeHtml(taskId)}</span>`;
  return `<a class="badge ${simStatusClass(task.test_status).replace("badge", "").trim()}" href="#simtests" data-open-sim-test="${escapeHtml(task.id)}">${escapeHtml(simStatusText(task.test_status))}</a>`;
}

function simPackageLink(pkg, fallback = "-") {
  if (!pkg) return `<span class="badge muted">未出</span>`;
  const name = String(pkg.name || "").trim();
  const url = safeUrl(pkg.registry_url || "");
  const cloud = String(pkg.cloud_dir || "");
  const label = name ? `已出` : "已出";
  const anchor = url ? `<a href="${escapeHtml(url)}" target="_blank" rel="noreferrer">${escapeHtml(label)}</a>` : `<span class="badge ok">${escapeHtml(label)}</span>`;
  return `${anchor}${cloud ? `<div class="meta"><code>${escapeHtml(cloud)}</code></div>` : ""}`;
}

function simNotifyText(task) {
  const status = String(task?.notify?.status || "");
  if (!status) return '<span class="badge muted">未发</span>';
  const cls = status === "success" ? "badge ok" : status === "partial" ? "badge" : "badge error";
  const text = status === "success" ? "成功" : status === "partial" ? "部分成功" : "失败";
  return `<span class="${cls}">${escapeHtml(text)}</span>`;
}

function simTaskMatchesFilter(task) {
  const statusFilter = $("#simTestStatusFilter")?.value || "all";
  if (statusFilter !== "all" && task.test_status !== statusFilter) return false;
  const search = String($("#simTestSearch")?.value || "").trim().toLowerCase();
  if (!search) return true;
  return [task.id, task.tag, task.version, task.note].some((value) => String(value || "").toLowerCase().includes(search));
}

function renderSimTestTasks() {
  const body = $("#simTestTasksBody");
  if (!body) return;
  const tasks = state.simTestTasks.filter(simTaskMatchesFilter);
  setText("#simTestCount", String(tasks.length));
  body.innerHTML = tasks.map((task) => {
    const expanded = state.expandedSimTestIds.has(task.id);
    const arm = task.packages?.arm;
    const debCount = Array.isArray(arm?.debs) ? arm.debs.length : 0;
    const residentLink = arm?.resident ? simPackageLink(arm.resident) : `<span class="badge muted">缺失</span>`;
    const report = task.report || {};
    const localReport = report.local_path ? `<a href="/api/sim-test-tasks/${encodeURIComponent(task.id)}/report" target="_blank" rel="noreferrer">webapp 报告</a>` : "";
    const remoteReport = report.url ? `<a href="${escapeHtml(safeUrl(report.url))}" target="_blank" rel="noreferrer">报告链接</a>` : "";
    const reportLink = localReport || remoteReport;
    const cloudReport = report.cloud_dir ? `<div class="meta"><code>${escapeHtml(report.cloud_dir)}</code></div>` : "";
    const pipeline = task.pipeline_url ? `<a href="${escapeHtml(safeUrl(task.pipeline_url))}" target="_blank" rel="noreferrer">pipeline</a>` : "";
    return `
      <tr class="sim-task-row" data-sim-task-row="${escapeHtml(task.id)}">
        <td><code>${escapeHtml(task.id)}</code><div class="meta">${escapeHtml(task.trigger || "")}${task.release_run_id ? ` · ${escapeHtml(task.release_run_id)}` : ""}</div></td>
        <td><code>${escapeHtml(task.tag)}</code><div class="meta">${escapeHtml(task.version || "")}</div></td>
        <td>${escapeHtml(simTargetText(task.test_target))}</td>
        <td>${simPackageLink(task.packages?.x86)}</td>
        <td>${residentLink}<div class="meta">deb: ${debCount} 项</div></td>
        <td>${simNotifyText(task)}</td>
        <td><span class="${simStatusClass(task.test_status)}">${escapeHtml(simStatusText(task.test_status))}</span>${task.error ? `<div class="meta sim-error">${escapeHtml(task.error)}</div>` : ""}</td>
        <td>${reportLink}${cloudReport}</td>
        <td class="sim-actions">
          <button type="button" class="secondary small" data-sim-renotify="${escapeHtml(task.id)}">重发通知</button>
          <button type="button" class="secondary small" data-sim-remark="${escapeHtml(task.id)}">重催</button>
          <button type="button" class="secondary small" data-sim-reupload="${escapeHtml(task.id)}">重传报告</button>
          <button type="button" class="danger small" data-sim-delete="${escapeHtml(task.id)}">删除</button>
          ${pipeline}
        </td>
      </tr>
      ${expanded ? renderSimTestDetail(task) : ""}
    `;
  }).join("") || '<tr><td colspan="9">暂无自动化测试任务</td></tr>';
}

function renderSimTestDetail(task) {
  const targets = Array.isArray(task.notify?.targets) ? task.notify.targets : [];
  const events = Array.isArray(task.events) ? task.events : [];
  const payloadText = task.payload ? JSON.stringify(task.payload, null, 2) : "暂无留存 payload";
  return `
    <tr class="sim-detail-row">
      <td colspan="9">
        <div class="sim-detail-grid">
          <div>
            <div class="eyebrow">任务详情</div>
            <div class="meta">创建：${escapeHtml(task.created_at || "-")} · 更新：${escapeHtml(task.updated_at || "-")} · 完成：${escapeHtml(task.finished_at || "-")}</div>
            <div class="meta">截止：${escapeHtml(task.deadline_at || "未设置")} · 超时：${escapeHtml(String(task.timeout_hours ?? ""))} 小时</div>
            <div class="button-row sim-timeout-row">
              <input type="number" min="0.1" max="720" step="0.1" value="${escapeHtml(String(task.timeout_hours ?? 24))}" data-sim-timeout-input="${escapeHtml(task.id)}" />
              <button type="button" class="secondary small" data-sim-timeout-save="${escapeHtml(task.id)}">调整超时</button>
            </div>
            <div class="eyebrow">时间线</div>
            <ul class="sim-timeline">${events.map((event) => `<li><code>${escapeHtml(event.status || "")}</code> ${escapeHtml(event.at || "")} <span class="meta">${escapeHtml(event.source || "")}</span></li>`).join("") || "<li>暂无</li>"}</ul>
          </div>
          <div>
            <div class="eyebrow">通知目标</div>
            <table class="sim-mini-table"><thead><tr><th>名称</th><th>状态</th><th>HTTP</th></tr></thead><tbody>
              ${targets.map((item) => `<tr><td>${escapeHtml(item.name || "-")}</td><td>${escapeHtml(item.status || "-")}</td><td>${escapeHtml(String(item.http_code ?? "-"))}</td></tr>`).join("") || '<tr><td colspan="3">暂无通知记录</td></tr>'}
            </tbody></table>
            <div class="eyebrow">payload 摘要</div>
            <pre class="terminal compact sim-payload">${escapeHtml(payloadText)}</pre>
          </div>
        </div>
      </td>
    </tr>
  `;
}

function toggleSimTestDetail(taskId) {
  if (state.expandedSimTestIds.has(taskId)) state.expandedSimTestIds.delete(taskId);
  else state.expandedSimTestIds.add(taskId);
  renderSimTestTasks();
}

async function createSimTestTask(form) {
  const button = $("#createSimTestBtn");
  const resultBox = $("#simTestCreateResult");
  if (button) {
    button.disabled = true;
    button.textContent = "创建中，请稍候…";
  }
  try {
    const result = await postJson("/api/sim-test-tasks/create", formValues(form));
    appendLog("创建自动化测试任务", result);
    const task = result.task || {};
    if (result.ok) {
      resultBox.className = "sim-create-result ok";
      resultBox.innerHTML = `任务已创建：<code>${escapeHtml(task.id || "")}</code>${task.pipeline_url ? ` · <a href="${escapeHtml(safeUrl(task.pipeline_url))}" target="_blank" rel="noreferrer">打开 pipeline</a>` : ""}`;
    } else {
      resultBox.className = "sim-create-result error";
      resultBox.textContent = result.error || "创建失败";
    }
  } catch (error) {
    appendLog("创建自动化测试任务失败", error.message);
    resultBox.className = "sim-create-result error";
    resultBox.textContent = error.message;
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "创建自动化任务并触发构建";
    }
    await refreshSimTests().catch((error) => appendLog("刷新自动化测试任务失败", error.message));
  }
}

async function refreshSimTests() {
  const result = await api("/api/sim-test-tasks");
  state.simTestTasks = result.tasks || [];
  renderSimTestTasks();
}

async function renotifySimTest(taskId, remark = false) {
  const path = remark ? `/api/sim-test-tasks/${encodeURIComponent(taskId)}/remark` : `/api/sim-test-tasks/${encodeURIComponent(taskId)}/renotify`;
  const result = await postJson(path, {});
  appendLog(remark ? "重催自动化测试" : "重发自动化测试通知", result);
  await refreshSimTests();
}

async function reuploadSimTestReport(taskId) {
  const result = await postJson(`/api/sim-test-tasks/${encodeURIComponent(taskId)}/report/reupload`, {});
  appendLog("重传测试报告", result);
  await refreshSimTests();
}

async function deleteSimTestTask(taskId) {
  if (!confirm(`确认删除自动化测试任务 ${taskId}？只删除 webapp 记录和本地报告，不删除 GitLab pipeline、Tag、registry 或云盘产物。`)) return;
  const result = await api(`/api/sim-test-tasks/${encodeURIComponent(taskId)}`, { method: "DELETE" });
  appendLog("删除自动化测试任务", result);
  state.expandedSimTestIds.delete(taskId);
  await refreshSimTests();
}

async function adjustSimTestTimeout(taskId) {
  const input = document.querySelector(`[data-sim-timeout-input="${CSS.escape(taskId)}"]`);
  const timeoutHours = Number(input?.value || 24);
  const result = await postJson(`/api/sim-test-tasks/${encodeURIComponent(taskId)}/timeout`, { timeout_hours: timeoutHours });
  appendLog("调整自动化测试超时", result);
  await refreshSimTests();
}

function syncSimPackageControls() {
  const simEnabled = state.config?.sim_package_enabled !== false;
  document.querySelectorAll("#scheduleForm, #manualReleaseForm, #hotfixReleaseForm").forEach((form) => {
    const checkbox = form.elements.build_sim_package;
    if (!checkbox) return;
    const matrixToggle = form.elements.config_matrix_enabled;
    const singleMode = matrixToggle ? !matrixToggle.checked : true;
    const available = simEnabled && singleMode;
    checkbox.disabled = !available;
    if (!available) checkbox.checked = false;
    const fields = form.querySelectorAll("[data-sim-package-fields] input, [data-sim-package-fields] select");
    const showFields = available && checkbox.checked;
    form.querySelector("[data-sim-package-fields]")?.classList.toggle("hidden", !showFields);
    fields.forEach((field) => {
      field.disabled = !showFields;
    });
    const toggle = form.querySelector("[data-sim-package-toggle]");
    toggle?.classList.toggle("hidden", !simEnabled);
    const hint = form.querySelector("[data-sim-package-hint]");
    if (hint) {
      hint.textContent = !simEnabled
        ? "x86 仿真包功能未启用。"
        : singleMode
          ? "仅单配置发版支持仿真包；勾选后会触发 sim_package_x86 链路。"
          : "双配置矩阵下不支持仿真包；关闭矩阵并选择一个 config 分支后才可勾选。";
    }
  });
}

function bindEvents() {
  $("#loginForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    showLoginMessage("");
    try {
      const data = await postJson("/api/login", formValues(event.currentTarget));
      state.session = data.session;
      renderSession();
      await refreshAll().catch((error) => appendLog("刷新失败", error.message));
    } catch (error) {
      showLoginMessage(error.message, true);
    }
  });

  $("#logoutBtn").addEventListener("click", async () => {
    await postJson("/api/logout", {});
    state.session = null;
    renderSession();
  });

  $("#refreshBtn").addEventListener("click", () => refreshWorkspace().catch((error) => appendLog("刷新失败", error.message)));
  $("#branchSearch").addEventListener("change", () => refreshAll().catch((error) => appendLog("搜索失败", error.message)));
  $("#overviewRepositoryFilter").addEventListener("change", () => {
    renderBranches();
    renderTags();
  });
  $("#branchTypeFilter").addEventListener("change", () => renderBranches());
  $("#clearLogBtn").addEventListener("click", () => {
    state.log = [];
    $("#logOutput").textContent = "暂无操作。";
  });

  document.querySelectorAll(".nav-item").forEach((button) => {
    button.addEventListener("click", () => switchView(button.dataset.view));
  });

  document.querySelectorAll(".repository-selector").forEach((selector) => {
    selector.addEventListener("change", () => {
      refreshOperationRefs().catch((error) => appendLog("刷新操作来源失败", error.message));
      renderTagDeleteOptions().catch((error) => appendLog("刷新可删除 Tag 失败", error.message));
      syncTagUpdateVersionControl();
      if (selector.id === "featurePackageRepositories") {
        refreshFeaturePackagePreview().catch((error) => setText("#featurePackageVersionPreview", error.message));
      }
    });
  });
  $("#tagForm")?.elements.update_version?.addEventListener("change", syncTagUpdateVersionControl);
  syncTagUpdateVersionControl();

  $("#featureForm").addEventListener("submit", (event) => {
    event.preventDefault();
    handleFeatureCreateSubmit(event.currentTarget);
  });
  $("#featureResultClose")?.addEventListener("click", closeFeatureResult);
  $("#featureResultModal")?.addEventListener("click", (event) => {
    if (event.target instanceof HTMLElement && event.target.hasAttribute("data-feature-result-close")) closeFeatureResult();
  });

  $("#featurePackageForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    handleFeaturePackageSubmit(event.currentTarget);
  });
  $("#featurePackageResultClose")?.addEventListener("click", closeFeaturePackageResult);
  $("#featurePackageResultModal")?.addEventListener("click", (event) => {
    if (event.target instanceof HTMLElement && event.target.hasAttribute("data-modal-close")) closeFeaturePackageResult();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && $("#featurePackageResultModal")?.classList.contains("open")) closeFeaturePackageResult();
    if (event.key === "Escape" && $("#featureResultModal")?.classList.contains("open")) closeFeatureResult();
  });
  $("#featurePackageForm")?.elements.ref?.addEventListener("change", () =>
    refreshFeaturePackagePreview().catch((error) => setText("#featurePackageVersionPreview", error.message)),
  );
  document.querySelectorAll("[data-config-matrix-toggle]").forEach((toggle) =>
    toggle.addEventListener("change", () => {
      syncConfigMatrixControls();
      syncSimPackageControls();
    }),
  );
  document.querySelectorAll('input[name="build_sim_package"]').forEach((input) => input.addEventListener("change", syncSimPackageControls));
  ["ref", "baseline_ref", "cloud_category"].forEach((name) => $("#featurePackageForm")?.elements[name]?.addEventListener("change", () =>
    refreshFeaturePackagePreview().catch((error) => setText("#featurePackageVersionPreview", error.message)),
  ));
  $("#hotfixBranchForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    createHotfixBranch(event.currentTarget).catch((error) => appendLog("创建 Hotfix 分支失败", error.message));
  });
  $("#hotfixBranchForm")?.addEventListener("input", updateHotfixBranchPreview);
  $("#hotfixBranchForm")?.addEventListener("change", updateHotfixBranchPreview);
  $("#hotfixReleaseForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    runHotfixRelease(event.currentTarget).catch((error) => appendLog("Hotfix 出包失败", error.message));
  });
  $("#hotfixCalculateBtn")?.addEventListener("click", () => refreshHotfixPreview());
  $("#hotfixBranchSelect")?.addEventListener("change", () =>
    refreshHotfixPreview().catch((error) => setText("#hotfixVersionPreview", error.message)),
  );
  $("#refreshHotfixBtn")?.addEventListener("click", () =>
    refreshHotfix().catch((error) => appendLog("刷新 Hotfix 记录失败", error.message)),
  );
  $("#hotfixRunsBody")?.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target.closest("[data-retry-version-merge], [data-delete-hotfix-run]") : null;
    if (!target) return;
    if (target.dataset.retryVersionMerge) {
      retryVersionMerge(target.dataset.retryVersionMerge)
        .then(() => refreshHotfix())
        .catch((error) => appendLog("重试版本号 MR 自动合并失败", error.message));
    } else if (target.dataset.deleteHotfixRun) {
      deleteHotfixRun(target.dataset.deleteHotfixRun).catch((error) => appendLog("删除 Hotfix 运行记录失败", error.message));
    }
  });
  $("#manualReleaseCalculateBtn")?.addEventListener("click", refreshManualReleasePreview);
  ["source_ref", "feature_fallback_ref", "version_prefix_mode", "manual_version_prefix", "force_week_bump"].forEach((name) => {
    $("#manualReleaseForm")?.elements[name]?.addEventListener("change", markManualReleasePreviewDirty);
  });

  $("#releaseForm").addEventListener("submit", (event) => {
    event.preventDefault();
    handleOperation("创建 release", "/api/release/create", event.currentTarget).catch((error) => appendLog("创建 release 失败", error.message));
  });

  $("#bugfixForm").addEventListener("submit", (event) => {
    event.preventDefault();
    handleOperation("创建 bugfix", "/api/bugfix/create", event.currentTarget).catch((error) => appendLog("创建 bugfix 失败", error.message));
  });

  $("#tagForm").addEventListener("submit", (event) => {
    event.preventDefault();
    handleOperation("创建 Tag", "/api/tags/create", event.currentTarget).catch((error) => appendLog("创建 Tag 失败", error.message));
  });
  $("#tagDeleteForm").addEventListener("submit", (event) => {
    event.preventDefault();
    handleOperation("批量删除 Tag", "/api/tags/delete", event.currentTarget).catch((error) => appendLog("批量删除 Tag 失败", error.message));
  });
  $("#simosTagDeleteForm").addEventListener("submit", (event) => {
    event.preventDefault();
    handleOperation("删除 simos Tag", "/api/tags/delete", event.currentTarget).catch((error) => appendLog("删除 simos Tag 失败", error.message));
  });
  $("#abortPendingVersionTagBtn").addEventListener("click", abortPendingVersionTag);
  $("#scheduleForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    saveSchedule(event.currentTarget).catch((error) => appendLog("保存自动任务失败", error.message));
  });
  $("#scheduleForm")?.addEventListener("input", renderSchedulePreviewFromForm);
  $("#scheduleForm")?.addEventListener("change", renderSchedulePreviewFromForm);
  $("#newScheduleBtn")?.addEventListener("click", () => fillScheduleForm(null));
  $("#scheduleDryRunBtn")?.addEventListener("click", () => dryRunSchedule().catch((error) => appendLog("自动任务试运行失败", error.message)));
  $("#refreshSchedulesBtn")?.addEventListener("click", () => refreshSchedules().catch((error) => appendLog("刷新自动任务失败", error.message)));
  $("#clearScheduleRunsBtn")?.addEventListener("click", () => clearReleaseRuns().catch((error) => appendLog("清空发版运行记录失败", error.message)));
  $("#manualReleaseForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    runManualRelease(event.currentTarget).catch((error) => appendLog("手动完整发版失败", error.message));
  });
  $("#rerunTagForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    rerunExistingTag(event.currentTarget).catch((error) => appendLog("重跑已有 Tag 失败", error.message));
  });
  $("#simTestForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    createSimTestTask(event.currentTarget).catch((error) => appendLog("创建自动化测试任务失败", error.message));
  });
  $("#simTestTagSearch")?.addEventListener("input", fillSimTestTagOptions);
  $("#simTestStatusFilter")?.addEventListener("change", renderSimTestTasks);
  $("#simTestSearch")?.addEventListener("input", renderSimTestTasks);
  $("#refreshSimTestsBtn")?.addEventListener("click", () => refreshSimTests().catch((error) => appendLog("刷新自动化测试任务失败", error.message)));
  $("#simTestTasksBody")?.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target.closest("[data-sim-renotify], [data-sim-remark], [data-sim-reupload], [data-sim-delete], [data-sim-timeout-save], [data-sim-task-row]") : null;
    if (!target) return;
    const taskId = target.dataset.simRenotify || target.dataset.simRemark || target.dataset.simReupload || target.dataset.simDelete || target.dataset.simTimeoutSave || target.dataset.simTaskRow;
    if (!taskId) return;
    if (target.dataset.simRenotify) {
      renotifySimTest(taskId, false).catch((error) => appendLog("重发通知失败", error.message));
    } else if (target.dataset.simRemark) {
      renotifySimTest(taskId, true).catch((error) => appendLog("重催失败", error.message));
    } else if (target.dataset.simReupload) {
      reuploadSimTestReport(taskId).catch((error) => appendLog("重传报告失败", error.message));
    } else if (target.dataset.simDelete) {
      deleteSimTestTask(taskId).catch((error) => appendLog("删除自动化测试任务失败", error.message));
    } else if (target.dataset.simTimeoutSave) {
      adjustSimTestTimeout(taskId).catch((error) => appendLog("调整超时失败", error.message));
    } else {
      toggleSimTestDetail(taskId);
    }
  });
  $("#scheduleRunsBody")?.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target.closest("[data-open-sim-test]") : null;
    if (!target?.dataset.openSimTest) return;
    state.expandedSimTestIds.add(target.dataset.openSimTest);
    switchView("simtests");
    renderSimTestTasks();
  });
  $("#refreshFeaturePackageRunsBtn")?.addEventListener("click", () => refreshAll().catch((error) => appendLog("刷新 Feature 构建记录失败", error.message)));
  $("#featurePackageRunsBody")?.addEventListener("click", (event) => {
    const button = event.target.closest(".feature-run-delete");
    if (!button) return;
    const runId = button.dataset.runId;
    if (!runId || !window.confirm("确定删除这条 Feature 构建记录吗？")) return;
    api(`/api/feature-package/runs/${encodeURIComponent(runId)}`, { method: "DELETE" })
      .then(() => refreshAll())
      .catch((error) => appendLog("删除 Feature 构建记录失败", error.message));
  });
  $("#scheduleListBody")?.addEventListener("click", (event) => {
    const editId = event.target.dataset.editSchedule;
    const deleteId = event.target.dataset.deleteSchedule;
    if (editId) {
      const schedule = state.schedules.find((item) => item.id === editId);
      if (schedule) fillScheduleForm(schedule);
    }
    if (deleteId) {
      deleteSchedule(deleteId).catch((error) => appendLog("删除自动任务失败", error.message));
    }
  });
  $("#scheduleRunsBody")?.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target.closest("[data-retry-version-merge], [data-delete-run]") : null;
    const retryRunId = target?.dataset.retryVersionMerge;
    const deleteRunId = target?.dataset.deleteRun;
    if (retryRunId) {
      retryVersionMerge(retryRunId).catch((error) => appendLog("重试版本号 MR 自动合并失败", error.message));
      return;
    }
    if (deleteRunId) {
      deleteReleaseRun(deleteRunId).catch((error) => appendLog("删除发版运行记录失败", error.message));
      return;
    }
    const selected = event.target instanceof Element ? event.target.closest("[data-select-resident-run]") : null;
    if (selected?.dataset.selectResidentRun) selectResidentRun(selected.dataset.selectResidentRun);
  });
  $("#scheduleRunsBody")?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const selected = event.target instanceof Element ? event.target.closest("[data-select-resident-run]") : null;
    if (!selected?.dataset.selectResidentRun) return;
    event.preventDefault();
    selectResidentRun(selected.dataset.selectResidentRun);
  });

  $("#repositoryForm").addEventListener("submit", (event) => {
    event.preventDefault();
    saveRepository(event.currentTarget).catch((error) => appendLog("保存仓库失败", error.message));
  });

  $("#resetRepositoryFormBtn").addEventListener("click", () => fillRepositoryForm(null));

  $("#accountForm")?.addEventListener("submit", (event) => {
    event.preventDefault();
    saveAccount(event.currentTarget).catch((error) => appendLog("保存账号失败", error.message));
  });
  $("#resetAccountFormBtn")?.addEventListener("click", resetAccountForm);
  $("#accountsBody")?.addEventListener("click", (event) => {
    const editId = event.target.dataset.editAccount;
    const deleteId = event.target.dataset.deleteAccount;
    if (editId) {
      const account = state.accounts.find((item) => item.username === editId);
      if (account) fillAccountForm(account);
    }
    if (deleteId) {
      deleteAccount(deleteId).catch((error) => appendLog("删除账号失败", error.message));
    }
  });

  $("#repositoriesBody").addEventListener("click", async (event) => {
    const editId = event.target.dataset.editRepo;
    const deleteId = event.target.dataset.deleteRepo;
    if (editId) {
      const repo = state.repositories.find((item) => item.id === editId);
      if (repo) fillRepositoryForm(repo);
    }
    if (deleteId) {
      if (!confirm(`确认删除仓库 ${deleteId}？`)) return;
      try {
        const result = await api(`/api/repositories/${encodeURIComponent(deleteId)}`, { method: "DELETE" });
        appendLog("删除仓库", result);
        await refreshAll();
      } catch (error) {
        appendLog("删除仓库失败", error.message);
      }
    }
  });
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

bindEvents();
fillRepositoryForm(null);
loadSession().catch((error) => showLoginMessage(error.message, true));

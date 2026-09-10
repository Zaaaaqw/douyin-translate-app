# One-Click TikTok Workflow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the existing Douyin translation workbench into a low-click workflow that automatically chooses English dubbing or original-audio publishing and works on desktop and mobile.

**Architecture:** Keep the proven capture, ASR, translation, dubbing, music, and TikTok Studio modules. Add a small SQLite-backed workflow layer and a new progressive-disclosure frontend; keep the current page at `/studio/legacy` until the new path is verified.

**Tech Stack:** Python 3.12, FastAPI, Pydantic, stdlib `sqlite3`, stdlib threads, vanilla HTML/CSS/JavaScript, existing FFmpeg/Faster-Whisper/Edge TTS/TikTok Studio helpers.

**Spec:** `docs/superpowers/specs/2026-09-10-one-click-tiktok-workflow-design.md`

## Global Constraints

- The default visible path is paste link → start → preview → public Studio handoff.
- `smart` mode translates spoken Chinese when speech exists and retains/ducks original audio.
- `original` mode keeps the source video and full original audio while translating only the publishing caption.
- `trending` mode runs smart processing and prepares up to three US trend-music suggestions for TikTok Studio.
- Existing media processing modules remain in place.
- Workflow state survives page reload and origin restart.
- The frontend uses vanilla HTML/CSS/JavaScript and has no build step.
- Sandbox direct-post controls stay under development/advanced UI.
- Secrets, media, models, browser profiles, logs, virtual environments, and build artifacts stay outside Git.

---

### Task 1: Safe Git Baseline and Isolated Worktree

**Files:**
- Modify: `.gitignore`
- Track: `douyin_translate_app/**/*.py`, `douyin_translate_app/templates/*.html`, `douyin_translate_app/tests/*.py`, `douyin_translate_app/README.md`, `start-workbench*.cmd`, `docs/superpowers/**/*.md`

**Interfaces:**
- Consumes: the current untracked source tree.
- Produces: a clean source-only baseline commit and branch `feature/one-click-workflow` in an isolated worktree.

- [ ] **Step 1: Extend `.gitignore` before staging**

```gitignore
.venv/
.buildvenv/
.packvenv/
.browser-use-venv/
.models/
.cache/
.edge-*/
.douyin-*/
.installer-test-*/
.tmp*/
captures/
translations/
发布包/
*.mp4
*.mov
*.webm
*.zip
*.7z*
*.log
*.log.*
data/*.sqlite3*
deployment/backups/
deployment/.edge-*/
deployment/cloudflare/*.env
deployment/cloudflare/*password*.txt
deployment/tiktok/
deployment/tiktok_studio/
__pycache__/
*.pyc
```

- [ ] **Step 2: Stage only source, tests, docs, and launchers**

Run:

```powershell
git add .gitignore douyin_translate_app start-workbench.cmd start-workbench-launcher.cmd docs/superpowers
git status --short
```

Expected: no media, credentials, virtual environments, logs, browser profiles, or build packages are staged.

- [ ] **Step 3: Run the existing baseline tests**

Run:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
.\.venv\Scripts\python.exe -B -m unittest discover -s douyin_translate_app\tests -v
node --check deployment\index-script-check.js
```

Expected: 80 Python tests pass; JavaScript syntax check exits 0.

- [ ] **Step 4: Commit baseline and create isolated worktree**

```powershell
git commit -m "chore: establish workbench source baseline"
git branch feature/one-click-workflow
git worktree add ..\DouyinLihuWorkbench-one-click feature/one-click-workflow
```

Expected: implementation runs in the sibling worktree, not on `master`.

---

### Task 2: SQLite Workflow Job Store

**Files:**
- Create: `douyin_translate_app/job_store.py`
- Create: `douyin_translate_app/tests/test_workflow.py`

**Interfaces:**
- Produces: `WorkflowJobStore(db_path: Path)`, `create(share_text: str, mode: str) -> dict`, `get(job_id: str) -> dict | None`, `list(limit: int = 100) -> list[dict]`, `update(job_id: str, **values) -> dict`, `mark_running_interrupted() -> int`.
- Stored statuses: `queued`, `running`, `ready`, `failed`, `cancelled`, `interrupted`.

- [ ] **Step 1: Write failing store tests**

```python
def test_job_store_persists_and_lists_newest_first(self):
    store = WorkflowJobStore(self.root / "jobs.sqlite3")
    first = store.create("https://v.douyin.com/first/", "smart")
    second = store.create("https://v.douyin.com/second/", "original")
    reopened = WorkflowJobStore(self.root / "jobs.sqlite3")
    self.assertEqual(reopened.get(first["job_id"])["mode"], "smart")
    self.assertEqual(reopened.list()[0]["job_id"], second["job_id"])

def test_job_store_marks_only_running_jobs_interrupted(self):
    running = self.store.create("one", "smart")
    ready = self.store.create("two", "original")
    self.store.update(running["job_id"], status="running")
    self.store.update(ready["job_id"], status="ready")
    self.assertEqual(self.store.mark_running_interrupted(), 1)
    self.assertEqual(self.store.get(running["job_id"])["status"], "interrupted")
    self.assertEqual(self.store.get(ready["job_id"])["status"], "ready")
```

- [ ] **Step 2: Run tests and verify RED**

Run: `.\.venv\Scripts\python.exe -B -m unittest douyin_translate_app.tests.test_workflow -v`

Expected: import failure for `douyin_translate_app.job_store`.

- [ ] **Step 3: Implement the minimal SQLite store**

Use one `workflow_jobs` table with scalar columns plus `result_json`. Open a new SQLite connection per method, enable WAL, serialize JSON with `ensure_ascii=False`, and guard updates with an `RLock`.

- [ ] **Step 4: Run targeted and full tests**

Expected: targeted tests pass, then all existing tests pass.

- [ ] **Step 5: Commit**

```powershell
git add douyin_translate_app/job_store.py douyin_translate_app/tests/test_workflow.py
git commit -m "feat: persist one-click workflow jobs"
```

---

### Task 3: Automatic Workflow Decision and Orchestration

**Files:**
- Create: `douyin_translate_app/workflow.py`
- Modify: `douyin_translate_app/tests/test_workflow.py`

**Interfaces:**
- Produces: `WorkflowServices` dataclass containing `capture`, `translate_speech`, `translate_caption`, `dub`, `get_item`, and optional `recommend_music` callables.
- Produces: `run_workflow(store, job_id, services) -> dict`.
- Produces: `NoSpeechDetected` exception used only at the orchestration boundary.
- Result fields: `video_id`, `effective_mode`, `speech_detected`, `media_kind`, `media_path`, `caption`, `music_recommendations`.

- [ ] **Step 1: Write failing smart/original/trending tests**

```python
def test_smart_workflow_dubs_when_speech_exists(self):
    services = fake_services(speech={"speech_detected": True}, dubbed_path="dubbed.mp4")
    result = run_workflow(self.store, self.job_id("smart"), services)
    self.assertEqual(result["effective_mode"], "dubbed")
    self.assertEqual(result["media_path"], "dubbed.mp4")
    self.assertEqual(services.calls, ["capture", "speech", "dub", "item"])

def test_smart_workflow_keeps_original_when_no_speech(self):
    services = fake_services(speech=NoSpeechDetected(), original_path="source.mp4")
    result = run_workflow(self.store, self.job_id("smart"), services)
    self.assertEqual(result["effective_mode"], "original")
    self.assertEqual(services.calls, ["capture", "speech", "caption", "item"])

def test_original_mode_never_runs_asr_or_dubbing(self):
    services = fake_services(original_path="source.mp4")
    run_workflow(self.store, self.job_id("original"), services)
    self.assertEqual(services.calls, ["capture", "caption", "item"])

def test_trending_mode_keeps_three_music_recommendations(self):
    services = fake_services(music=[{"title": str(i)} for i in range(5)])
    result = run_workflow(self.store, self.job_id("trending"), services)
    self.assertEqual(len(result["music_recommendations"]), 3)
```

- [ ] **Step 2: Verify RED**

Expected: `workflow` module or requested symbols are missing.

- [ ] **Step 3: Implement minimal staged orchestration**

Update the store at each stage. Map capture to 5–25%, speech/caption to 30–60%, dubbing to 65–95%, and final preparation to 100%. Catch `NoSpeechDetected` only in `smart` and `trending`; all other exceptions mark the job `failed` with the current stage preserved.

- [ ] **Step 4: Verify GREEN and full regression**

- [ ] **Step 5: Commit**

```powershell
git add douyin_translate_app/workflow.py douyin_translate_app/tests/test_workflow.py
git commit -m "feat: orchestrate automatic video processing"
```

---

### Task 4: Workflow API Adapters

**Files:**
- Modify: `douyin_translate_app/app.py`
- Modify: `douyin_translate_app/tests/test_workflow.py`

**Interfaces:**
- Add request model `CreateWorkflowRequest(share_text, mode)` with `mode` matching `smart|original|trending`.
- Add routes `POST /api/workflows`, `GET /api/workflows`, `GET /api/workflows/{job_id}`, `POST /api/workflows/{job_id}/retry`, and `POST /api/workflows/{job_id}/cancel`.
- The adapter translates only the publishing caption for original-audio jobs and maps the known no-speech HTTP 400 to `NoSpeechDetected`.

- [ ] **Step 1: Write failing API tests**

Create a temporary `WorkflowJobStore`, patch the app store and thread launcher, POST a smart job, and assert HTTP 200 with a persisted queued job. Assert invalid modes return 422 and unknown job IDs return 404.

- [ ] **Step 2: Verify RED**

- [ ] **Step 3: Add API adapters and daemon runner**

The route returns immediately after creating the job. A daemon thread receives only the job ID; all durable state comes from SQLite.

- [ ] **Step 4: Verify GREEN and full regression**

- [ ] **Step 5: Commit**

```powershell
git add douyin_translate_app/app.py douyin_translate_app/tests/test_workflow.py
git commit -m "feat: expose durable workflow API"
```

---

### Task 5: Responsive Low-Click Studio UI

**Files:**
- Create: `douyin_translate_app/templates/studio_v2.html`
- Create: `douyin_translate_app/static/studio.css`
- Create: `douyin_translate_app/static/studio.js`
- Modify: `douyin_translate_app/app.py`
- Modify: `douyin_translate_app/tests/test_workflow.py`

**Interfaces:**
- `/studio` serves the new page.
- `/studio/legacy` serves the existing page.
- UI consumes only `/api/workflows*` for processing.
- Visible modes are `智能处理`, `保留原声`, `热点音乐`.

- [ ] **Step 1: Write failing UI contract tests**

```python
def test_new_studio_exposes_one_primary_start_action(self):
    html = STUDIO_V2_HTML.read_text(encoding="utf-8")
    self.assertEqual(html.count('id="startWorkflow"'), 1)
    self.assertIn('value="smart"', html)
    self.assertIn('value="original"', html)
    self.assertIn('value="trending"', html)
    self.assertNotIn('SELF_ONLY', html)
    self.assertNotIn('download_workers', html)

def test_mobile_css_has_single_column_breakpoint(self):
    css = STUDIO_CSS.read_text(encoding="utf-8")
    self.assertIn('@media (max-width: 760px)', css)
    self.assertIn('position: sticky', css)
```

- [ ] **Step 2: Verify RED**

- [ ] **Step 3: Create the new page and asset routes**

Use a compact composer, four status tabs, task rows, one detail drawer, and a sticky mobile action bar. Only load video after the user opens a ready job.

- [ ] **Step 4: Add JavaScript syntax and UI tests**

Extract the new script or run `node --check douyin_translate_app/static/studio.js`.

- [ ] **Step 5: Verify full regression and commit**

```powershell
git add douyin_translate_app/templates/studio_v2.html douyin_translate_app/static douyin_translate_app/app.py douyin_translate_app/tests/test_workflow.py
git commit -m "feat: add focused responsive workflow studio"
```

---

### Task 6: Original-Video Studio Publishing and Mobile Handoff

**Files:**
- Modify: `douyin_translate_app/app.py`
- Modify: `douyin_translate_app/static/studio.js`
- Modify: `douyin_translate_app/templates/studio_v2.html`
- Modify: `douyin_translate_app/tests/test_workflow.py`

**Interfaces:**
- Add `GET /api/workflows/{job_id}/publish-package` returning caption, media URL, download filename, media kind, and music suggestions.
- Add `POST /api/workflows/{job_id}/studio` accepting editable caption and optional music query.
- Add `GET /api/workflows/{job_id}/download` with attachment disposition.
- Studio route uses the job's original media for `original` jobs and dubbed media for `dubbed` jobs.

- [ ] **Step 1: Write failing original-media and token-boundary tests**

Assert original jobs launch Studio with source MP4, dubbed jobs use the English output, paths outside the library are rejected, and the mobile package never returns filesystem paths.

- [ ] **Step 2: Verify RED**

- [ ] **Step 3: Implement publish package, Studio handoff, clipboard/share fallback**

On mobile, use `navigator.share({files})` when supported; otherwise download the media, copy the caption, and show one instruction to open TikTok.

- [ ] **Step 4: Verify GREEN and commit**

```powershell
git add douyin_translate_app/app.py douyin_translate_app/static/studio.js douyin_translate_app/templates/studio_v2.html douyin_translate_app/tests/test_workflow.py
git commit -m "feat: publish original or dubbed media from desktop and mobile"
```

---

### Task 7: Single-Instance Runtime and End-to-End Verification

**Files:**
- Modify: `start-workbench.cmd`
- Modify: `deployment/cloudflare/run-lihu-origin.ps1`
- Modify: `deployment/cloudflare/origin-watchdog.ps1`
- Create: `deployment/verify-one-click-workflow.ps1`
- Modify: `douyin_translate_app/README.md`

**Interfaces:**
- Exactly one process owns port 8765.
- Exactly one configured Cloudflare connector serves the workbench hostname.
- Verification script checks health, authenticated studio, workflow creation, persistence after restart, JavaScript syntax, and test suite.

- [ ] **Step 1: Add a failing dry-run verification for duplicate origin ownership**

The script must report failure when more than one process listens on 8765 or more than one scheduled origin task is enabled.

- [ ] **Step 2: Replace blind restarts with listener-aware startup**

The supervisor checks the existing listener command line and health before starting a new origin. The watchdog restarts the owner task once and waits for health instead of spawning another copy.

- [ ] **Step 3: Run complete verification**

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
.\.venv\Scripts\python.exe -B -m unittest discover -s douyin_translate_app\tests -v
node --check douyin_translate_app\static\studio.js
powershell -ExecutionPolicy Bypass -File deployment\verify-one-click-workflow.ps1
```

Expected: all tests pass, new studio returns 200 with authentication, one workflow survives restart, one origin listener, one tunnel owner.

- [ ] **Step 4: Commit**

```powershell
git add start-workbench.cmd deployment/cloudflare deployment/verify-one-click-workflow.ps1 douyin_translate_app/README.md
git commit -m "fix: make workbench deployment single-instance and recoverable"
```

---

### Task 8: Final Review and Controlled Merge

**Files:**
- Review all files changed since the baseline commit.

- [ ] **Step 1: Run fresh full verification**

Run the Task 7 commands and record exact pass counts and health output.

- [ ] **Step 2: Review requirements against the design specification**

Confirm each acceptance criterion in section 10 of the spec with an automated assertion or manual browser result.

- [ ] **Step 3: Merge only after verification**

Merge `feature/one-click-workflow` into `master`, restart the single origin task, and keep `/studio/legacy` available during the stabilization period.


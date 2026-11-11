# 丽湖视频工作室

这个本地页面复用已安装的 Agent Reach 配置，扫描抖音抓取产物并生成：

- `caption_en.txt`：英文标题/文案
- `tiktok_caption_en.txt`：英文文案与英文话题，可直接复制到 TikTok
- `transcript_en.txt`：完整英文口播稿
- `translation.json`：中英文结构化数据，后续 TikTok 发布模块直接读取
- `voice_en.mp3`：MoneyPrinterTurbo Edge TTS 英文配音
- `subtitles_en.srt`：与英文配音时间戳对齐的字幕
- `video_en_dubbed.mp4`：保留原画面、替换原声并烧录英文字幕的成片

## 支持的输入

1. 上传创作者本人原创的 MP4、MOV 或 WebM 视频（正式内容发布流程的首选入口）。
2. 页面顶部直接粘贴本人拥有完整发布权的抖音短链、完整链接或分享文案。
3. Agent Reach 标准产物：`info.json` + `script.md`
4. 当前目录已有格式：`script_<视频ID>.md`
5. 当前目录已有格式：`douyin_video_<视频ID>_transcript.txt`

新抓取的文件放进素材目录后，点击页面里的“重新扫描”即可出现。

## 一键抓取视频

1. 在页面顶部粘贴抖音复制出来的链接或整段分享文案。
2. 点击“一键抓取并入库”。
3. 页面会解析作品 ID、标题、作者、时长和公开视频地址，将原视频保存为 `douyin_video_<视频ID>.mp4`。
4. 同时生成 `captures/<视频ID>/info.json`、`script.md` 和文案文本，并立即显示在素材列表。

已经下载过的同一作品会命中缓存，不会重复下载。勾选“抓取后自动翻译英文文案”可在入库后继续生成 TikTok 英文文案。

## TikTok Content Posting API

运行凭据保存在服务端 `deployment/cloudflare/tiktok_credentials.env`，前端页面不接触 Client Secret。Sandbox 使用 `SELF_ONLY` 验证完整发布流程；公开隐私选项以每次打开发布窗口时最新的 `creator_info` 响应为准。

服务端已经保存的视频在正式审核前应切换为 `PULL_FROM_URL`：

```text
TIKTOK_TRANSFER_MODE=PULL_FROM_URL
TIKTOK_MEDIA_BASE_URL=https://media.example.com/tiktok-media
TIKTOK_MEDIA_SIGNING_SECRET=<随机长密钥>
```

切换前需在 TikTok Developer Portal 的 Content Posting API → **Verify domains** 中验证 `media.example.com` 域名。应用会为每次发布生成短时有效的签名 HTTPS 媒体地址；本机 Sandbox 调试可继续使用 `FILE_UPLOAD`。

发布窗口包含以下用户控制：

- 每次打开时读取并展示当前 TikTok 创作者昵称和最新能力；
- 文案可编辑，隐私级别必须手动选择；
- 评论、Duet、Stitch 默认关闭，并随账号能力置灰；
- 商业内容披露及 Promotional content / Paid partnership 提示；
- Music Usage Confirmation、品牌内容政策、内容权利和本次发布同意；
- 视频预览、时长校验和发布状态轮询。

## 修改视频目录

在页面顶部的“视频目录”输入框粘贴本机文件夹完整路径，然后点击“应用并扫描”。
设置会保存到 `douyin_translate_app/settings.json`，下次启动自动沿用。

例如：

```text
D:\抖音抓取结果
```

## 选择要翻译的视频

- 勾选每条视频左侧的复选框，点击“翻译选中视频”。
- “全选”用于快速选择当前目录里的所有视频。
- 每条视频仍然保留独立的“一键翻译”按钮。

## 生成英文配音视频

1. 选择英文声音和语速。
2. 勾选带本地 MP4 的视频。
3. 点击“生成选中英文成片”，或者使用单条视频里的“生成英文配音视频”。

处理管线复用 `G:\MoneyPrinterTurbo\MoneyPrinterTurbo`：Edge TTS 生成英文配音和时间戳，FFmpeg 替换原声、烧录字幕。英文稿会先按原视频时长进行口播适配，然后保留全部画面并按配音总时长微调播放速度。

## 启动

双击项目根目录的 `启动一键翻译.cmd`，然后打开：

```text
http://127.0.0.1:8765
```

默认复用：

```text
D:\AgentReach\src\social-post-extractor-mcp\config\social-post-extractor.env
```

默认使用其中的 `CLEAN_MODEL`。也可在启动前设置：

```powershell
$env:TRANSLATE_MODEL="模型名称"
$env:DOUYIN_LIBRARY_ROOT="抖音抓取产物目录"
```

## 测试

```powershell
& 'D:\AgentReach\src\social-post-extractor-mcp\.venv\Scripts\python.exe' `
  -m unittest discover -s douyin_translate_app\tests -v
```

## TikTok 发布前智能匹配 BGM（v1.6.0）

1. 打开某条英文成片的“发布到 TikTok”。
2. 在“本地授权 BGM 智能匹配”中选择“自动匹配”，工作台会依据中英文文案、标签、旅行场景、节奏和氛围排序。
3. 调整音乐音量；默认 12%，并启用“旁白出现时自动压低音乐”。
4. 点击“生成带 BGM 预览”，播放确认后再勾选发布确认并提交。
5. 可上传本人创作或已获许可的 MP3、M4A、AAC、WAV、FLAC、OGG、OPUS，单个文件最大 80MB；填写氛围和关键词能提高匹配准确度。

曲库目录：`deployment/bgm_library`。工作台附带三首无外部采样的原创入门音乐：Shanghai City Pop、Night Skyline、Slow Garden Walk。混音只重编码 AAC 音轨，视频流使用 `copy`，因此保留原成片分辨率、帧率和画质。

TikTok 的视频 Direct Post API不包含原生曲库选曲字段；若要添加 TikTok 原生热门音乐，请使用素材卡片上的“Studio 辅助公开发布”，在 TikTok 编辑流程中选曲。


## 英文成片保留原音乐（v1.6.1）

- 生成英文成片时默认混入原视频音轨，原音乐音量默认为 28%。
- 英文旁白出现时使用侧链压缩自动降低原声音量，让旁白更清楚。
- 工作台可关闭保留选项、调整原音乐音量，或关闭自动压低。
- 原视频音轨会随画面一起变速，确保音乐与输出画面持续对齐。


## 抓取媒体流校验（v1.6.2）

- 每次下载后使用 FFmpeg 校验画面流，纯音频响应不会进入视频库。
- 浏览器解析会依次尝试多个媒体候选，随后自动切换公共原画解析通道。
- 缓存素材会在复用前校验；发现仅含音轨时，成片流程会自动重新抓取。
- 公共解析请求增加三次短间隔重试，降低临时网络复位造成的失败。
## 语音识别提速（v1.6.3）

- 批量识别保留时间戳，字幕按句切分（单段约 1～5 秒），不再出现约 30 秒一整段。
- 语音模型由常驻 `local_whisper_transcribe.py --serve` 进程加载一次后复用；空闲 10 分钟自动退出释放内存，识别任务串行执行避免抢占 CPU。
  - `SPEECH_ASR_WORKER=0`：退回每次新建子进程的旧方式。
  - `SPEECH_ASR_WORKER_IDLE_SECONDS`：空闲退出时间，默认 600。
- CPU 推理默认最多 4 线程（超线程反而更慢）。
- 英文时间轴翻译最多 3 批并发（`translate_asr_segments.py --concurrency`）。

# 一键 TikTok 工作流

新版 `/studio` 只保留一个核心流程：粘贴抖音链接，选择处理方式，然后等待任务进入“待发布”。

- **智能处理**：识别中文口播；有口播时生成英文配音和英文字幕，无口播时保留原视频音乐并只翻译发布文案。
- **保留原声**：跳过语音识别与配音，保留原视频声音，只生成英文 TikTok 文案。
- **热点音乐**：在智能处理结果上推荐最多三首美国区热门歌曲，并将第一首带入 TikTok Studio 搜索。

桌面端点击“在 TikTok Studio 发布”会打开可见 Edge 并填入视频、文案和音乐搜索词；手机端优先调用系统分享菜单，设备不支持文件分享时会下载视频并复制文案。旧工作台临时保留在 `/studio/legacy`。

## 运行与验收

双击根目录 `start-workbench.cmd`。启动器会先检查 8765 端口：健康工作台已运行时只打开页面；其他程序占用端口时停止启动并显示 PID，避免产生第二个源站。

Cloudflare 持久运行使用：

- `deployment/cloudflare/run-lihu-origin.ps1`：命名互斥锁 + 监听进程核验；
- `deployment/cloudflare/origin-watchdog.ps1`：一次性恢复源站和 Tunnel，不盲目叠加进程；
- `deployment/cloudflare/ensure-lihu-origin.ps1`：兼容现有计划任务的入口。

完整验收（以 PowerShell 运行）：

```powershell
powershell -ExecutionPolicy Bypass -File deployment\verify-one-click-workflow.ps1
```

验收脚本检查：8765 单监听者、单源站计划任务、单 Tunnel 连接器、本地健康、管理页面鉴权、SQLite 跨进程持久化、前端 JavaScript 语法和完整 Python 回归测试。

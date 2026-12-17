<div align="center">

# 抖音选品智能体

**Douyin AI Workbench · 一句话驱动的内容生产链路**

从选品、爆款视频拆解、脚本分镜，到 AI 生图与 Seedance 成片，一套本地优先的 AI 内容工作台。

![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C)
![faster-whisper](https://img.shields.io/badge/ASR-faster--whisper-2E8B57)
![Playwright](https://img.shields.io/badge/Browser-Playwright-2EAD33)
![Seedance](https://img.shields.io/badge/Video-Seedance%202.5-FF5A1F)
![DashScope](https://img.shields.io/badge/Image-DashScope-FF6A00)

</div>

---

## 一句话，跑通从爆品到成片的全链路

输入一句自然语言需求，系统会自动完成：

**意图解析 → 商品榜单采集 → 竞品详情补全 → TopN 选品 → 爆款视频拆解 → 框架入库 → 脚本 / 分镜 / 口播稿 → AI 生图 → Seedance 参考图生视频 → 成片拼接**

所有产物都沉淀在本地的素材库、框架库和视频网址库中；所有动作都会进入任务列表与不可篡改的审计日志。下次遇到同类商品，直接复用框架和提示词即可。

```mermaid
flowchart LR
    A["一句话需求"] --> B["意图解析"]
    B --> C["榜单采集"]
    C --> D["TopN 选品"]
    D --> E["爆款视频拆解"]
    E --> F["框架库"]
    F --> G["脚本 / 分镜 / 口播"]
    G --> H["AI 生图"]
    H --> I["Seedance 成片"]
    I --> J["素材库 · 任务 · 审计"]
```

## ✨ 核心能力

| 模块 | 能力 |
| --- | --- |
| **Agent 指挥中心** | 一句话解析成结构化槽位（关键词、类目、价格、佣金率、排序、TopN），由 LangGraph 编排「解析 → 搜索 → 补详情 → 排序 → 取 TopN」全流程。 |
| **视频拆解** | 上传 MP4 或粘贴抖音视频链接，自动抽音轨、抽关键帧，ASR 逐句转写，多模态模型提炼爆款框架：钩子、分段结构、画面脚本、口播文案、信任背书。 |
| **智能选品** | 从关键词到直播/短视频榜单，识别商品并抓取关联爆款视频；支持竞品详情、视频链接收集与框架相似度去重。 |
| **脚本生成** | 拿爆款框架产出可拍脚本，支持三种模式：**模板**（只拆结构）、**换商品**（保留话术换主体）、**改文案**（画面沿用、口播重写）。 |
| **AI 生图** | 阿里百炼 Qwen / Wanx，支持图生图与文生图；生成的图片自动入库，同时保留提示词、模型和参考素材。 |
| **成片合成** | 分镜生成逐镜提示词，调用 Seedance 2.5 参考图生视频；支持商品图、场景图、数字人素材，多镜头自动下载、拼接并带音轨输出。 |
| **资产沉淀** | 素材库、数字人库、视频网址库、框架库，支持标签、检索、复制提示词与三态生命周期管理。 |
| **治理与审计** | 任务列表按日期分组、可筛选；审计日志采用 append-only JSONL + 哈希链 + head 校验，任何改动都会在校验时暴露。 |
| **零成本演示** | 内置 `fake` provider，可在不消耗模型额度的前提下跑通选品到成片的完整链路，用于开发、演示和回归测试；一键切换到真实能力。 |

## 🖥️ 界面预览

| 视频拆解 | 脚本生成 |
| --- | --- |
| ![视频拆解](screenshots/breakdown.png) | ![脚本生成](screenshots/script.png) |
| **框架库** | **成片合成** |
| ![框架库](screenshots/frameworks.png) | ![成片合成](screenshots/compose.png) |
| **素材库** | **审计日志** |
| ![素材库](screenshots/library.png) | ![审计日志](screenshots/audit.png) |

## 🚀 快速开始

### 1. 环境要求

- **Python 3.12+**
- **FFmpeg**（音频提取、关键帧抽取、视频拼接）
- **Google Chrome**（真实抖店 / 抖音账号采集，以及本地登录态保存）
- 一个 OpenAI 兼容的文本大模型接口（DeepSeek、Qwen、本地模型网关等均可）

安装 FFmpeg：

```powershell
# Windows
winget install Gyan.FFmpeg

# macOS
brew install ffmpeg

# Ubuntu / Debian
sudo apt-get install ffmpeg
```

### 2. 获取代码并安装依赖

```bash
git clone https://github.com/Su-205/douyin-ai-workbench.git
cd douyin-ai-workbench

python -m venv .venv
# Windows
.\.venv\Scripts\activate
# macOS / Linux
# source .venv/bin/activate

pip install -r requirements.txt
```

### 3. 配置环境变量

```powershell
# Windows
copy .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

编辑 `.env`，至少填写文本模型地址与密钥：

```dotenv
LLM_BASE=https://your-llm-endpoint/v1
LLM_KEY=your-api-key
LLM_MODEL=deepseek-v4.1-flash
```

需要真实选品、真实出片或 AI 生图时，再按需填写 `ARK_API_KEY`、`DASHSCOPE_API_KEY` 等配置。

### 4. 启动

```bash
python server.py 7860
```

打开 <http://127.0.0.1:7860>。

首次使用视频拆解时，faster-whisper 会自动下载语音识别模型到 `models/whisper/`，下载完成后后续启动直接复用。

## 🔌 能力开关

所有外部依赖都通过环境变量切换，上层业务代码无需改动：

| 变量 | 作用 | 取值 |
| --- | --- | --- |
| `LLM_BASE` / `LLM_KEY` / `LLM_MODEL` | 文本大模型（OpenAI 兼容 Chat Completions） | 任意兼容网关 |
| `DOUYIN_PROVIDER` | 选品数据源 | `fake` / `live` |
| `VIDEO_PROVIDER` | 视频生成引擎 | `fake` / `seedance` |
| `ANALYZE_MODE` | 视频解析方式 | `fixture` / `live` |
| `ASR_MODE` | 语音转写方式 | `live` / `fixture` |
| `DASHSCOPE_API_KEY` | 阿里百炼 AI 生图 | 控制台获取 |
| `ARK_API_KEY` | 火山方舟 Seedance | 控制台获取 |
| `WHISPER_MODEL` | 语音识别模型 | `tiny` / `base` / `small` / `medium` / `large-v3` |

**无外部账号演示：**

```dotenv
DOUYIN_PROVIDER=fake
ANALYZE_MODE=fixture
VIDEO_PROVIDER=fake
```

此时选品和成片走本地仿真与 ffmpeg 占位视频，完整链路照常运行，不产生视频生成费用；文本模型仍按 `.env` 中的配置调用。

**真实链路：**

```dotenv
DOUYIN_PROVIDER=live
VIDEO_PROVIDER=seedance
ANALYZE_MODE=live
```

`DOUYIN_PROVIDER=live` 需要先在本地保存登录态：

```bash
python login.py        # 抖店 / 罗盘
python login_douyin.py # 抖音
```

登录态保存在本地 `.browser-profile/storage_state.json`，已加入 `.gitignore`。

## 🧱 项目结构

```text
.
├── agent/              # 业务核心：选品、视频理解、脚本、分镜、成片、素材、审计
├── tools/              # 命令行工具：登录、采集、拆解、导出、自测
├── web/                # 单页工作台（原生 HTML / CSS / JS，零构建）
├── screenshots/        # README 预览图
├── server.py           # 本地 HTTP 服务与 REST API
├── login.py            # 抖店 / 罗盘登录态
├── login_douyin.py     # 抖音登录态
├── open_rank.py        # 打开罗盘榜单
├── requirements.txt
├── .env.example
└── .gitignore
```

## 🛡️ 安全与数据

- `.env`、`.browser-profile/`、`key/`、`data/`、`models/` 等本地敏感内容均已加入 `.gitignore`，不会进入仓库。
- 登录态只保存在本机，不随代码分发；接口密钥全部通过环境变量注入。
- 采集仅围绕公开的商品与视频信息，不涉及个人隐私数据。
- 审计日志只追加、不修改，带 `prev_hash → hash` 链与 `head.json` 尾部校验，可随时通过 `GET /api/audit/verify` 验证完整性。
- 任务列表与审计日志在界面中均为只读视图，操作记录可追溯。

## 🧰 技术栈

- **后端**：Python 标准库 `ThreadingHTTPServer` + 模块化 `agent` 业务包
- **流程编排**：LangGraph `StateGraph`
- **视频理解**：FFmpeg + faster-whisper + 视觉语言模型
- **浏览器自动化**：Playwright（Chrome）
- **视频生成**：火山方舟 Seedance 2.5 参考图生视频
- **图片生成**：阿里百炼 DashScope（Qwen / Wanx）
- **前端**：单文件原生 HTML / CSS / JS，无需构建

---

<div align="center">

**找爆品 · 拆爆款 · 换商品 · 出新片**

</div>

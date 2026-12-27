# 系统架构

本仓库包含两条相互衔接的自动化链路：**内容生产（video-pipeline）** 与 **B站运营（bilibili-bot）**，共用同一角色设定（青羽 / Occamy）与论文日更数据源。

## 整体架构图

```mermaid
flowchart TB
    subgraph EXT["外部数据源与服务"]
        ARXIV["arXiv / arxiv-push\ndaily.json"]
        COMFY["ComfyUI 8188\nKrea2 / MOSS 生图"]
        ACE["ComfyUI 8189\nACE-Music BGM"]
        LLM["OpenAI 兼容 LLM\n写作 / 导演 / 视觉 QC"]
        TTS["GPT-SoVITS TTS\nfaster-whisper 对齐"]
        BILI["B站 API\n评论 / 动态 / 私信 / 投稿"]
        MAIL["邮件通知\nmail_notify"]
    end

    subgraph VP["video-pipeline/（每日论文视频生成）"]
        V1["run_daily.py\n选题 · 调度 · 发送闸门"]
        V2["paper_assets_docling.py\nPDF 解析 · 图注锚定抽图"]
        V3["krea_figures.py / image_qc.py\n补图 · Occamy 硬伤 QC"]
        V4["remotion-next-20261129/production.py\nWriter → Director 多轮审片"]
        V5["prepare.mjs / render.mjs\nRemotion 渲染 1280x720@30fps"]
        V6["align.py / recovery.py\n字幕时间轴对齐 · 恢复"]
    end

    subgraph BOT["bilibili-bot/（B站 AI 角色运营）"]
        B1["ai.py\n评论监听 · 记忆 · 调度"]
        B2["Proactive.py\n主动浏览 · 评论 · 互动"]
        B3["daily_review.py / daily_executor.py\n数据日报 · 策略进化"]
        B4["dynamic.py / mirror_watch.py\n每日论文动态"]
        B5["local-chat.py + chat.html\nWeb 面板 · 本地聊天"]
        B6["comment_media.py / local_moss.py\n评论配图 · 表情"]
        B7["config.py / private_messages.py\n配置热更新 · 私信安全"]
    end

    ARXIV --> V1
    ARXIV --> B3
    ARXIV --> B4
    V1 --> V2 --> V3 --> V4 --> V5 --> V6 --> V1
    V2 <--> COMFY
    V3 <--> COMFY
    V4 <--> LLM
    V4 <--> ACE
    V6 <--> TTS
    V1 --> MAIL
    V1 -.->|"成片 / 论文摘要"| B4

    B1 <--> BILI
    B2 <--> BILI
    B4 <--> BILI
    B7 <--> BILI
    B1 <--> LLM
    B2 <--> LLM
    B3 --> B1
    B1 --> B6
    B6 <--> COMFY
    B5 <--> B1
```

## 视频生成链路（详细）

```mermaid
sequenceDiagram
    participant S as run_daily.py
    participant P as paper_assets_docling
    participant G as ComfyUI / QC
    participant D as production.py (Writer + Director)
    participant R as Remotion + align.py
    participant M as 邮件 / 闸门

    S->>S: 同步当日 daily.json → paper.json
    S->>P: 提取论文正文与图注锚定图卡
    P->>G: 真图不足时补 Krea2 示意图
    G-->>P: 候选图 + Occamy 视觉 QC
    S->>D: 启动 production.py --batch
    loop 最多 MAX_ROUNDS = 5 轮
        D->>D: Writer 生成分镜与中文稿
        D->>R: prepare + render + align
        R-->>D: 成片、字幕相似度、motion、duration
        D->>D: Director 按事实纪律审片
        Note over D: pass=false 且 issues 非空 → 携带意见重写
    end
    D-->>S: approved manifest（六项检查全通过）
    S->>M: 录制发送回执并邮件投递
```

**关键闸门**（`approved_output()`，`video-pipeline/run_daily.py`）：
`director.pass is True`、`issues` 为空、`director_unavailable` 为假、渲染引擎为 `remotion`，且 `subtitle_eq_voice`、`motion_ok`、`duration_ok`、`audio_present`、`resolution_ok` 五项全为真，文件需 ≥ 100KB。通过前不发送。

## B站 bot 链路（详细）

```mermaid
flowchart LR
    subgraph IN["输入"]
        C1["新评论 / 楼中楼"]
        C2["新私信"]
        C3["推荐 / 关注视频"]
        C4["arxiv-push daily.json"]
    end
    subgraph CORE["运行时"]
        M1["ai.py\n事件循环 · 人格 · 记忆"]
        M2["embedding + 好感度\n长期记忆检索"]
        M3["LLM 路由\n主模型 / 备用 / NPU"]
        M4["安全闸门\n外链隔离 · 字幕闸门 · 去重"]
    end
    subgraph OUT["输出"]
        O1["评论 / 带图回复"]
        O2["点赞 · 投币 · 收藏 · 关注"]
        O3["每日动态"]
    end
    C1 --> M1
    C2 --> M1
    C3 --> M3
    C4 --> O3
    M1 <--> M2
    M1 <--> M3
    M1 --> M4 --> O1
    M3 --> M4 --> O2
```

## 路径与部署配置

代码不再写死原机器路径，由 [`paths.py`](../video-pipeline/paths.py) 与 [`paths.py`](../bilibili-bot/paths.py) 统一推导：

- 项目根目录默认取 `paths.py` 所在目录；可用 `DAILY_VIDEO_ROOT` / `BILI_BOT_ROOT` 覆盖。
- 外部服务与协作路径通过环境变量注入，完整清单见 `video-pipeline/config.example.env` 与 `bilibili-bot/config.example.env`。
- 仅保留少量**外部服务约定路径**作为默认值（如 `/opt/arxiv-push/daily.json`、`/opt/comfy-api/api_key`），它们都可通过 `ARXIV_DAILY_FILE`、`COMFY_API_KEY_FILE` 覆盖，不属于本机专属路径。

## 持久化与恢复

- 视频管线：`out/runs/remotion-<date>-<hash>/` 按论文与素材哈希分阶段；`checkpoints.json` + `recovery.py` 支持 `--resume <run>/round-N` 跳过已完成阶段，`pipeline.lock` 防止同论文并发。
- Bot：`data/` 保存记忆、好感度、用户档案、调度状态与锁文件；`config.json` 热更新，运行时凭据不入库。

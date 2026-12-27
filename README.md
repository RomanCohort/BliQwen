# BliQwen

**每日论文视频生成管线 + B站 AI 角色 bot** —— 从 arXiv 论文自动生成中文讲解视频，并由同一个「青羽 / Occamy」角色在 B站回复评论、发动态、主动浏览与互动。

[实际视频案例](examples/README.md) · [系统架构](docs/ARCHITECTURE.md) · [量化指标](docs/METRICS.md) · [个人贡献](docs/CONTRIBUTIONS.md) · [许可证说明](LICENSES.md)

---

## 两个子系统

| 模块 | 定位 | 主要入口 | 说明 |
|---|---|---|---|
| [`video-pipeline/`](video-pipeline/README.md) | 每日论文视频生成 | `run_daily.py`、`remotion-next-20261129/production.py` | 论文抓取 → 图注锚定抽图 → 视觉自检 → 导演/写稿 → Remotion 渲染 → 字幕对齐 → 审片 → 邮件发送 |
| [`bilibili-bot/`](bilibili-bot/README.md) | B站 AI 角色运营 | `ai.py`、`Proactive.py`、`dynamic.py`、`local-chat.py` | 评论/私信回复、主动浏览与互动、每日论文动态、Web 面板、长期记忆与好感度 |

两者通过共享的论文摘要（`daily.json`）、B站 Cookie 与角色设定衔接：视频管线负责「生产内容」，bot 负责「发布和运营互动」。

---

## 快速预览

- [2026-12-25 · arXiv:2612.37989](examples/2026-12-25-2612.37989.mp4) — 146.2s，1280×720，导演审片通过（[元数据](examples/2026-12-25-2612.37989.manifest.json)）
- [2026-12-26 · arXiv:2612.40991](examples/2026-12-26-2612.40991.mp4) — 103.3s，1280×720，导演审片通过（[元数据](examples/2026-12-26-2612.40991.manifest.json)）

---

## 仓库结构

```text
BliQwen/
├── README.md                 # 本文件
├── LICENSES.md               # 各模块与第三方素材的许可证说明
├── docs/
│   ├── ARCHITECTURE.md       # 整体架构图与数据流
│   ├── METRICS.md            # 运行指标与实测数据
│   └── CONTRIBUTIONS.md      # 个人贡献集中说明
├── examples/                 # 真实生成的成片 MP4 + 审片元数据
├── video-pipeline/           # 每日论文视频生成管线
└── bilibili-bot/             # B站 AI 角色 bot（含 AGPL-3.0 与表情素材）
```

---

## 配置与安全

仓库**不含任何凭据、Cookie、API Key 或运行数据**。`config.json`、`cookies.txt`、`.review_env`、`.env`、`data/`、`logs/`、`state/`、`out/` 等均由 `.gitignore` 排除。

两份配置示例说明了全部可覆盖的路径与环境变量：

- [`video-pipeline/config.example.env`](video-pipeline/config.example.env)
- [`bilibili-bot/config.example.env`](bilibili-bot/config.example.env)

原生产部署路径不再硬编码在代码中：根目录由 `paths.py` 按脚本位置推导，外部路径由环境变量覆盖（详见 [架构文档](docs/ARCHITECTURE.md#路径与部署配置)）。

---

## 许可证

代码与素材来源不同，按模块分别适用不同协议，详见 [LICENSES.md](LICENSES.md)。简表：

| 范围 | 许可证 |
|---|---|
| `bilibili-bot/` 主体代码 | AGPL-3.0（见 `bilibili-bot/LICENSE`） |
| `video-pipeline/src/upstream/` | MIT（见其中 `LICENSE`） |
| 角色立绘与表情 PNG | CC BY-NC-SA 4.0（见两处 `CREDITS.md`） |
| 本仓库新增的编排、文档、配置 | 见 [LICENSES.md](LICENSES.md) |

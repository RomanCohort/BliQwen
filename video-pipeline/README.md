# 每日论文视频生成管线

从 arXiv 论文到中文讲解成片（Remotion）的每日生成管线。实际成片见 [`../examples/`](../examples/README.md)，整体架构见 [`../docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md)，指标见 [`../docs/METRICS.md`](../docs/METRICS.md)。

## 主要组成

- `paths.py` + `config.example.env` — 统一路径与环境配置，无机器专属硬编码
- `run_daily.py` — 顶层调度：选题、运行生成器、交付闸门与邮件发送
- `daily_pipeline.py`、`daily_report.py` — 论文抓取、稿件与报告
- `paper_assets_docling.py`、`paper_assets.py`、`krea_figures.py`、`image_qc.py` — 论文素材抽取、Krea2 补图与 Occamy 视觉自检
- `remotion-next-20261129/` — Remotion 渲染模板
  - `production.py` — Writer → Director 多轮审片、背景/BGM、字幕全流程编排
  - `prepare.mjs`、`render.mjs`、`align.py`、`recovery.py` — 素材准备、渲染、对齐与检查点续跑
  - `src/video.tsx`、`src/index.tsx`、`src/upstream/`（MIT，见其中 `LICENSE`）— 视频组件与排版
- `shared/` — 角色立绘与表情素材（CC BY-NC-SA 4.0，见 `CREDITS.md`）

## 运行依赖

- Python 3.13+、Node.js（Remotion 4.0.547）、ffmpeg
- 本机 ComfyUI（8188 生图、8189 ACE-Music BGM）、GPT-SoVITS TTS、faster-whisper 对齐
- `mail_notify.py` 负责失败/成片邮件通知；路径由 `MAIL_NOTIFY_DIR` 指定，默认取项目根目录的上一级

## 配置与隐私

`cookies.txt`、`cookies.txt.master`、`.deepseek_key`、`state/`、`out/`、`logs/`、`reports/`、`figs/`、`frames/`、`audio/`、`artifacts/`、`node_modules/`、`.venv/` 均未随仓库提供。部署时把 `config.example.env` 中的变量按实际环境设置即可；许可证见 [`../LICENSES.md`](../LICENSES.md)。

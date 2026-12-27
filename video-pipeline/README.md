# 每日论文视频生成管线

从 arXiv 论文到成片（Remotion）的每日生成管线，原部署路径 `C:\qwen-api\daily-video`。

## 主要组成

- `run_daily.py` — 顶层调度：选题、运行生成器、审查与邮件/微信发送
- `daily_pipeline.py`、`daily_report.py` — 论文抓取、稿件与报告
- `paper_assets_docling.py`、`paper_assets.py`、`krea_figures.py`、`image_qc.py` — 论文素材抽取、补图与视觉自检
- `remotion-next-20261129/` — Remotion 渲染模板
  - `production.py` — 导演/写稿/图片/字幕/BGM 全流程编排
  - `prepare.mjs`、`render.mjs`、`align.py`、`recovery.py` — 素材准备、渲染、对齐与恢复
  - `src/video.tsx`、`src/index.tsx`、`src/upstream/` — 视频组件与排版
- `shared/` — 角色立绘与表情素材

## 运行依赖

- Python 3.13+、Node.js（Remotion 4.0.547）、ffmpeg
- 本机 ComfyUI（8188 生图、8189 ACE-Music BGM）、TTS/ASR 服务
- `mail_notify.py`（位于 `C:\qwen-api` 根目录）负责失败/成片邮件通知

## 配置与隐私

`cookies.txt`、`cookies.txt.master`、`.deepseek_key`、`state/`、`out/`、`logs/`、`reports/`、`figs/`、`frames/`、`audio/`、`artifacts/`、`node_modules/`、`.venv/` 均未随仓库提供，需在运行环境自行准备。文件中引用的 `C:\qwen-api` 等绝对路径按实际部署位置调整。

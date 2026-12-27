# BliQwen

视频生成管线与 B站 bot 的代码归档。

## 目录

- `video-pipeline/` — 每日论文视频生成管线（开发机 `C:\qwen-api\daily-video`）
  - 入口：`run_daily.py`（调度/发送），`remotion-next-20261129/production.py`（Remotion 视频生成）
  - 详见 `video-pipeline/README.md`
- `bilibili-bot/` — B站 AI 角色 bot（服务器 `/opt/bilibili-ai-bot`）
  - 入口：`ai.py`（评论）、`Proactive.py`（主动浏览）、`dynamic.py`（每日动态）、`local-chat.py`（Web 面板）
  - 详见 `bilibili-bot/README.md` 与 `bilibili-bot/LOCAL_DEPLOYMENT.md`

## 安全说明

仓库不含任何凭据、Cookie、API Key 或运行数据。`config.json`、`cookies.txt`、`.review_env`、`.env`、`data/`、`logs/`、`state/`、`out/` 等均由 `.gitignore` 排除，部署前请按各子目录的说明自行填写。

`video-pipeline/` 中的绝对路径（`C:\qwen-api\daily-video`）与 `bilibili-bot/` 中的服务器路径（`/opt/bilibili-ai-bot`）保留原部署形态，迁移时需要相应调整。

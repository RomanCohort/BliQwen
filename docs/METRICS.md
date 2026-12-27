# 运行指标与实测数据

以下指标来自代码中的配置常量，以及两个随仓库归档的真实成片元数据（`examples/*.manifest.json`）。所有数值均标注来源，未做外推。

## 视频生成管线

### 配置常量（来源：代码）

| 指标 | 数值 | 位置 |
|---|---|---|
| 导演审片最大轮数 | `MAX_ROUNDS = 5` | `video-pipeline/daily_pipeline.py:62` |
| 背景图单次超时 | `COMFY_BG_TIMEOUT = 900s` | `video-pipeline/daily_pipeline.py:65` |
| BGM 原始片段时长 | `BGM_SECONDS = 45.0s` | `video-pipeline/remotion-next-20261129/production.py:78` |
| BGM 循环床时长 | `BGM_BED_SECONDS = 600s` | 同上 `:80` |
| BGM 目标均值响度 | `BGM_MEAN_DB = -40.0 dB` | 同上 `:82` |
| BGM 生成超时 | `BGM_TIMEOUT = 1500s` | 同上 `:86` |
| 渲染分辨率 / 帧率 | `1280x720` / `30 fps` | 两份示例 manifest |
| 交付前强制检查 | 字幕等于语音、动态幅度、时长、音轨、分辨率（5 项）+ 导演通过 | `run_daily.py:approved_output()` |

### 真实成片实测（来源：`examples/*.manifest.json`）

| 日期 | arXiv | 时长 | 文件大小 | 背景生成耗时 | 背景 QC 尝试 | 字幕相似度范围 | motion Δmean | 导演审片 |
|---|---|---:|---:|---:|---:|---|---:|---|
| 2026-12-25 | 2612.37989 | 146.219s | 10,588,109 B | 1247.7s | 1（首次通过） | 0.832–0.957 | 26.73 | `pass: true`, `issues: []` |
| 2026-12-26 | 2612.40991 | 103.339s | 8,204,967 B | 450.4s | 1（首次通过） | 0.854–1.000 | 51.02 | `pass: true`, `issues: []` |

两份成片均为 `round-1` 一轮通过，六项自动检查（`subtitle_eq_voice`、`duration_ok`、`audio_present`、`resolution_ok`、`engine_ok`、`motion_ok`）全为 `true`，`blank_frame_indexes` 为空。

对应视频：[2026-12-25](examples/2026-12-25-2612.37989.mp4) · [2026-12-26](examples/2026-12-26-2612.40991.mp4)

## B站 bot

### 代码规模与测试

| 指标 | 数值 | 说明 |
|---|---|---|
| 单元测试文件 | 4 个 | `bilibili-bot/tests/` |
| 本地可运行用例 | 23 passed, 27 subtests passed | 在 Windows 本地执行 `python -m pytest tests -q`（`test_gemma_tasks.py` 中 6 个用例依赖 Linux `/proc/net/tcp` 与 `fcntl`，需在 Linux 服务器环境运行） |
| 角色表情素材 | 11 张 PNG | `bilibili-bot/assets/comment_expressions/` |
| 视频角色立绘 | 11 张 PNG | `video-pipeline/shared/character/poses/` |

### 运行时指标来源

Bot 的行为/安全策略由 `config.json`（运行时生成、不入库）控制，包含休眠时段、评论/私信轮询上限、外链白名单、好感度阈值与主动互动频率等；实际调用量、限流与回复率写在 `data/` 与 `logs/`（均不入库）。因此本仓库只给出**可复现的代码结构指标**，不虚构线上运营数字。

需要实测运营指标时，请在部署环境汇总 `data/daily_review/` 的报告与 `data/logs/bot.out.log`。

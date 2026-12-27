# 个人贡献

本仓库在开源社区项目的基础上持续二次开发。以下按模块集中列出本仓库作者（RomanCohort）的原始工作，以区别于上游代码与第三方素材。

## 视频生成管线（`video-pipeline/`）

- **Remotion 渲染模板与入口**：以 `remotion-next-20261129/` 替代早期 Live2D + Chrome CDP 方案，`production.py` 编排从论文素材到成片的完整流程；`run_daily.py` 负责调度、发送闸门与回执记录。
- **事实纪律审片闭环**：Writer → Director 多轮重写（`MAX_ROUNDS = 5`），Director 的 JSON verdict 支持 `pass` / `issues` / `uncovered` / `notes`；畸形 verdict 只废当前轮，不中断后续轮次；`director_grid_label` 改用 `story_id` 避免按错意见改稿。
- **论文素材链路**：`paper_assets_docling.py` 用 docling 解析正文，图注锚定带裁切抽图（替代漏图的 pymupdf 图元检测），并在真图不足时调用本机 ComfyUI Krea2 补示意图；`image_qc.py` + Occamy 视觉硬伤检测带 seed 重试与 `qc_attempts` 追溯。
- **字幕与音画一致性**：`align.py` 接 GPT-SoVITS + faster-whisper 时间轴对齐并设 MKL 线程限制；`recovery.py` 做检查点哈希与 `--resume` 续跑；交付前强制校验字幕/语音一致、音轨、时长、分辨率和动态幅度。
- **BGM 集成**：`production.py` 接 ComfyUI 8189 的 ACE-Music-V1-Flash，6 种平静纯音乐风格按日期+论文哈希轮换，45s 片段拼 600s 床并压到 -40dB；`prepare.mjs`、`src/video.tsx`、`recovery.py` 同步接入，失败不阻塞成片。
- **可观测性与恢复**：`daily_pipeline.py` 的 `sd.cpp` 事件日志、超时现场快照、开机探测与健康报告；`heartbeat_check.py`、`notify_failure.py` 负责心跳与失败告警。

## B站 bot（`bilibili-bot/`）

- **角色与人设系统**：青羽 / Occamy 人格、心情、多人格、好感度与关系等级、长期记忆（本地 ONNX embedding + 语义检索）、用户档案，与本地聊天共享记忆。
- **B站运营闭环**：`ai.py` 评论/私信监听与回复，`Proactive.py` 主动刷视频、评论与点赞/投币/收藏/关注，`dynamic.py` 每日论文动态，`mirror_watch.py` 动态镜像，`potatoes_dynamic.py` 刊物动态。
- **评论配图与视觉 QC**：`comment_media.py`、`comment_expressions.py` 支持顶层评论带图与表情；`local_moss.py`、`local_krea2.py` 对接本机生图；动态/评论图接入 Occamy 硬伤 QC 与换 seed 重试。
- **数据自学习闭环**：`daily_review.py` 采集 B站数据并生成两级 DeepSeek 日报，`daily_executor.py` 把建议派给模型执行并自动备份/回滚，`daily_heat_evolve.py` 把评论策略推到开发机做 CORAL 进化。
- **安全与可靠性**：B站 WBI 签名、Cookie 自动刷新与自愈、撞锁补发、私信外链隔离与拉黑、字幕闸门、限流/超时/重试上限，`local-chat.py` + `chat.html` 提供本地 Web 面板与首次随机密码。
- **测试**：`tests/` 下 4 个单元测试文件覆盖二维码登录、私信安全、本地部署与 NPU 任务路由。

## 工程化与开源整理

- 将原机器专属绝对路径收敛到 `paths.py` + `config.example.env`，补齐顶层 README、架构图、指标、案例与分模块许可证说明。
- 归档两期实际生成并通过审片的成片及元数据，便于复现与评估。

## 上游与第三方致谢

- `bilibili-bot/` 基于社区开源项目 [chenluQwQ/bilibili-ai-bot](https://github.com/chenluQwQ/bilibili-ai-bot)，按 AGPL-3.0 继续开发；保留了原有 LICENSE。
- `video-pipeline/src/upstream/` 为 Zehao Jin 的 Remotion 排版组件，MIT 许可。
- 角色形象与表情素材来自社区同人衍生链，详见 `bilibili-bot/assets/comment_expressions/CREDITS.md` 与 `video-pipeline/shared/character/CREDITS.md`（CC BY-NC-SA 4.0）。

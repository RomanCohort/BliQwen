# 实际生成的视频案例

以下两期均为 `video-pipeline/` 在真实生产环境中从 arXiv 论文自动生成、通过全部自动检查与导演审片并投递的成片，未做人工剪辑。`*.manifest.json` 是对应 `reviewed-result.json` 去掉本机路径后的归档元数据。

## 案例 1 · 2026-12-25

- **视频**：[`2026-12-25-2612.37989.mp4`](2026-12-25-2612.37989.mp4)（10.6 MB）
- **元数据**：[`2026-12-25-2612.37989.manifest.json`](2026-12-25-2612.37989.manifest.json)
- **论文**：[arXiv:2612.37989](https://arxiv.org/abs/2612.37989v1) — *Higher-order Lie group solvers for protein backbone generative models*
- **时长 / 规格**：146.219s，1280×720，30fps，Remotion
- **审片**：`round-1` 一轮通过，`director.pass = true`，`issues = []`
- **画面与音轨**：Krea2 背景生成 1247.7s，视觉 QC 首次通过；GPT-SoVITS 中文配音 + faster-whisper 对齐，字幕相似度 0.832–0.957；motion Δmean 26.73，无空白帧

## 案例 2 · 2026-12-26

- **视频**：[`2026-12-26-2612.40991.mp4`](2026-12-26-2612.40991.mp4)（8.2 MB）
- **元数据**：[`2026-12-26-2612.40991.manifest.json`](2026-12-26-2612.40991.manifest.json)
- **论文**：[arXiv:2612.40991](https://arxiv.org/abs/2612.40991v1) — *EmoLoop: A Looped Vision-Language Model for Emotion Recognition and Understanding*
- **时长 / 规格**：103.339s，1280×720，30fps，Remotion
- **审片**：`round-1` 一轮通过，`director.pass = true`，`issues = []`
- **画面与音轨**：Krea2 背景生成 450.4s，视觉 QC 首次通过；GPT-SoVITS 中文配音 + faster-whisper 对齐，字幕相似度 0.854–1.000；motion Δmean 51.02，无空白帧

## 共同特征

两期均满足 `approved_output()` 的全部闸门：导演通过、`issues` 为空、渲染引擎为 `remotion`、`subtitle_eq_voice` / `motion_ok` / `duration_ok` / `audio_present` / `resolution_ok` 五项全为 `true`。更多指标见 [docs/METRICS.md](../docs/METRICS.md)。

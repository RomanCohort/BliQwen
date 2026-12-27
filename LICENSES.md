# 许可证说明

本仓库合并了多个来源的代码与素材，**不同目录适用不同协议**，不能整体视作单一许可证。使用前请按目录核对。

## 总览

| 路径 | 来源 | 许可证 |
|---|---|---|
| `bilibili-bot/` 主体代码 | 基于 [chenluQwQ/bilibili-ai-bot](https://github.com/chenluQwQ/bilibili-ai-bot) 二次开发 | **AGPL-3.0**（全文见 [`bilibili-bot/LICENSE`](bilibili-bot/LICENSE)） |
| `bilibili-bot/tests/` | 随 bot 附带的单元测试 | AGPL-3.0 |
| `video-pipeline/src/upstream/` | Zehao Jin 的 Remotion 排版组件 | **MIT**（全文见 [`video-pipeline/src/upstream/LICENSE`](video-pipeline/src/upstream/LICENSE)） |
| `video-pipeline/` 其余代码 | 本仓库原创编排与改造 | 见下方「原创代码」 |
| `bilibili-bot/assets/comment_expressions/*.png` | 青羽 / Occamy 社区同人衍生角色表情 | **CC BY-NC-SA 4.0**（见 [`CREDITS.md`](bilibili-bot/assets/comment_expressions/CREDITS.md)） |
| `video-pipeline/shared/character/` | 青羽 / Occamy 立绘与表情 | **CC BY-NC-SA 4.0**（见 [`CREDITS.md`](video-pipeline/shared/character/CREDITS.md)） |
| `video-pipeline/remotion-next-20261129/qr-romancohort.png` | 站主二维码图片 | 仅作本仓库功能演示，不含第三方再授权 |

## 原创代码

`video-pipeline/` 中除 `src/upstream/` 外的编排、审片、素材抽取、BGM、字幕对齐与恢复逻辑，以及根目录 `paths.py`、文档、配置示例、案例元数据，为本仓库作者在 AGPL-3.0 基础上新增的原创实现。考虑到 `video-pipeline/` 与 `bilibili-bot/` 存在共享角色设定与交互调用，建议整个仓库按 **AGPL-3.0** 使用与再分发；`src/upstream/` 的 MIT 文件保留其原始授权，不受影响。

## 角色素材来源链（重要）

青羽 / Occamy 是社区同人衍生角色，不是 Qwen 或 Occamy 官方角色。角色设定与基础立绘的参考链：

- [hunmer/aboutme-pets](https://github.com/hunmer/aboutme-pets)（Qwen 动作素材与参考）
- [lokicorvus/crosspet](https://github.com/lokicorvus/crosspet)（角色设定与基础立绘；原型追溯至 B站 ZipZipPipe）
- [角色设定](https://github.com/lokicorvus/crosspet/blob/main/art/角色/qwen.md) · [授权说明](https://github.com/lokicorvus/crosspet/blob/main/characters/LICENSE.md) · [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)

按已查阅的来源记录，相关角色素材遵循 **CC BY-NC-SA 4.0**（署名、非商业、相同方式共享）。对外使用请保留来源链；模型代码或权重的许可证不替代角色图像的授权，本仓库不替第三方重新授权。

## 第三方依赖

`Requirements.txt`、`requirements.snapshot.txt`、`package.json` 与 `package-lock.json` 中列出的第三方库（requests、openai、flask、remotion、pymupdf、docling 等）各自遵循其上游许可证，未随本仓库重新分发源码或二进制。

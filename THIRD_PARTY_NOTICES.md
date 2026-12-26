# 第三方声明

本文件列出随本项目分发的第三方作品及其许可信息。本项目自身的许可见根目录 `LICENSE`。

## 上游项目

本项目参考并移植自 **GZT2023/xQcify-for-dsh**：

- 项目地址：https://github.com/GZT2023/xQcify-for-dsh
- 许可：MIT License
- 上游版权声明：Copyright (c) 2026 wishlessable and contributors

随本项目包含的上游内容：

- `lib/xqc_engine.py`：上游规则引擎（源自其 `engine.js`，而上游声明该文件又移植自 xQcify-for-Codex）的纯 Python 移植，相关文件头保留版权与许可指向；
- `lib/corpus/literals.json`、`lib/corpus/scenes.json`、`lib/corpus/voice.json`：从上游提取的词库/语料，元数据保留上游来源、版权、MIT 许可及源文件哈希；
- `lib/corpus/NOTICE.txt`：上游完整 MIT 许可原文，随词库一并保留。

上游 `LICENSE` 原文载明：xQcify-for-DSH 是 xQcify-for-Codex（https://github.com/wishlessable/xQcify-for-Codex）的移植；其重写引擎、场景语料与语音片段源自该项目的 MIT 许可源码（`FullRewrite.cs`、`Scenes.cs`、`VoiceData.cs`）。该说明与完整许可文本见 `lib/corpus/NOTICE.txt`。

MIT 许可允许使用、复制、修改、合并、发布、分发、再许可和/或销售，但须在副本或实质部分中保留版权声明与许可声明。上游内容按“原样”提供，不附带任何明示或暗示的担保；完整条款以上游许可原文为准。

本项目的自然化点评层（`lib/xqc_flavor.py`、`lib/corpus/xqcflavor.json`）、Windows 输入框适配与控制层等，按根目录 `LICENSE` 的 MIT 许可提供。

## 非官方声明

**xqc-style 是独立的、非官方的社区项目，与 xQc 或 OpenAI 无关联，也未获其赞助、认可或背书。** 项目名称和风格描述仅用于说明改写风格；相关名称归其各自权利人所有。上游 README 同样声明其为独立、非官方社区移植，未获 xQc 或 OpenAI 背书。

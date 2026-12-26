# xqc-style · 终端运行的 xQc 风格改写器（Windows）

把**当前焦点输入框**里的文字原地改成 xQc 讲话风格，面向 Windows 上可通过 UI Automation 读写、并接受模拟粘贴的编辑框，例如网页/Electron 的 `<textarea>`、`<input>`、`contenteditable` 编辑区，以及原生 Win32 Edit 等。也可以在终端里直接把一段文字变成 xQc 风格。

- **完全离线**：无网络请求、无模型调用；规则与句池全部随项目分发。
- **自然化点评层**：默认输出围绕输入提炼出的短锚点，从口语句池拼装点评，不再整句复读原文，也不是大模型。
- **参考并移植自** [GZT2023/xQcify-for-dsh](https://github.com/GZT2023/xQcify-for-dsh)（MIT，Copyright (c) 2026 wishlessable and contributors），详见[第三方声明](THIRD_PARTY_NOTICES.md)。
- **非官方社区项目**，与 xQc 或 OpenAI 无关联。
- 项目地址：[ChaLunRon/xqc-style](https://github.com/ChaLunRon/xqc-style)（欢迎 Star / Issue / PR）。
- 改写记录、日志与导出默认写入项目目录（脚本所在目录）下的 `records/`、`logs/`、`exports/`，均在运行时生成，发布包不包含这些运行产物。

## 快速开始

克隆仓库（或下载 ZIP 解压后进入目录）：

```bat
git clone https://github.com/ChaLunRon/xqc-style.git
cd xqc-style
```

在**项目目录（脚本所在目录）**打开终端，先安装依赖：

```bat
python -m pip install -r requirements.txt
```

然后按需运行：

```bat
:: 1) 改写当前焦点输入框：先把光标放进输入框（网页 AI / 记事本 / 聊天窗口…），再运行
python xqc.py

:: 2) 直接改一段文字（不碰任何输入框），打印结果并写入产物
python xqc.py "帮我写个周报，不要太长"

:: 3) 常驻热键（前台）：Ctrl+Alt+X 就地改写；Ctrl+Alt+Z 撤销；Ctrl+Alt+Q 退出
python xqc.py daemon
```

也可以双击 `启动热键守护.bat`（后台启动守护进程），或把 `xqc.bat` 所在目录加入 PATH 后直接 `xqc "文字"` / `xqc daemon`。两个 `.bat` 会优先使用 `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`，不存在时回退到 PATH 中的 `python`。

### 开关与状态提示（一眼确认开着还是关着）

**无参数双击 `xqc.bat` 就是开关**：没开时双击 → 开启；开着时再双击 → 关闭。窗口会打印结果并停住：

- 开启后：`已开启。守护进程正在运行，热键立即生效` + 当前热键与 pid，并提示再次双击 `xqc.bat` 即可关闭。
- 关闭后：`已关闭。守护进程现已停止，热键 Ctrl+Alt+X / Ctrl+Alt+Z 不再起作用`，并提示再次双击即可重新开启。

**四种方式随时确认状态：**

| 方式 | 开着的样子 | 关着的样子 |
| --- | --- | --- |
| 系统托盘图标（任务栏右下角，可能在 `^` 溢出面板里） | 🟢 绿色圆底 + 黄色闪电 | 图标消失 |
| 悬停或右键托盘图标 | 菜单第一行 `● 运行中 (pid xxxx)`，tooltip 写明状态与热键 | — |
| Windows 气泡通知 | 开启/停止/改写成功/改写失败/撤销均有对应提示；成功显示字数变化，失败说明原因（如“焦点不在输入框”） | 关闭提示会说明热键已停止、如何重新开启 |
| 终端 `python xqc.py status`（或 `xqc.bat status`） | `● 守护进程：运行中（pid …）` 与热键列表（退出码 `0`） | `○ 守护进程：未运行（热键现在不起作用）`（退出码 `3`） |

命令行等价操作：`python xqc.py start`（只开）、`stop`（只关）、`toggle`（开↔关）。托盘右键菜单也能直接「改写当前输入框 / 撤销上一次改写 / 查看状态 / 打开记录文件夹 / 关闭守护（退出热键）」。

状态判定以内核对象和真实进程为准，而不是只看日志：守护进程持有按 pid 命名的 mutex，并在 `logs/daemon.pid`、`logs/daemon.state.json` 登记状态；进程被强杀时系统自动回收 mutex，`status` 随即报告未运行。重复双击或重复 `start` 不会起第二个实例。关闭时热键会被注销。托盘图标与气泡由 `pystray` + Pillow 提供，属于**可选增强**：即使它们缺失或初始化失败，开关控制、终端状态、日志与热键改写仍正常，只是没有托盘和气泡。

## 两种使用方式

### A. 就地改写当前输入框

1. 点进要改写的输入框，让光标停在里面（草稿可以是刚打的，也可以是粘贴进来的）。
2. 按 `Ctrl+Alt+X`（或运行 `python xqc.py`）。
3. 脚本读出输入框里的文字 → 用本地规则引擎改写成 xQc 风格 → 写回同一个输入框（只粘贴，不发送）→ 回读确认。
4. 不满意就按 `Ctrl+Alt+Z`：仅当输入框当前内容仍等于上一次写回产物时，才把原文放回；中途又改过字就不动它。

命令行等价操作：

| 命令 | 作用 |
| --- | --- |
| `python xqc.py` | 改写当前焦点输入框并写回（打印原文与产物） |
| `python xqc.py --dry` | 只看改写预览，不写入输入框（仍保存产物记录） |
| `python xqc.py --inspect` | 只读显示当前焦点输入框的识别结果（进程、控件类型、UIA 能力、草稿） |
| `python xqc.py --undo` | 撤销最近一次已写回的改写 |
| `python xqc.py daemon` | 启动常驻热键守护进程（前台，Ctrl+C 可退出） |
| `python xqc.py toggle` | 开↔关切换（双击 `xqc.bat` 走这个） |
| `python xqc.py status` | 查看开着还是关着（运行中退出码 `0` / 未运行退出码 `3`） |
| `python xqc.py start` / `stop` | 只开启 / 只关闭（后台启动） |
| `python xqc.py "文字"` / `--text "文字"` / `--stdin` | 文本模式：改写文字并打印，不碰输入框 |

热键：`Ctrl+Alt+X` 改写，`Ctrl+Alt+Z` 撤销，`Ctrl+Alt+Q` 退出。若 `Ctrl+Alt+X` 已被其他程序占用，改写热键会自动退到 `Ctrl+Alt+Shift+X`，启动时终端与日志会注明。热键回调会先等修饰键松开再操作（最长等 1.2 秒），避免 Ctrl/Alt 干扰粘贴。

### B. 命令行的“文字 → xQc 风格”转换

```bat
python xqc.py "这个接口有时候很慢，帮我看下"
python xqc.py --text "把首页按钮改大一点"
echo 周末去爬山吧 | python xqc.py --stdin
```

改写采用「自然化点评」结构：**默认不再整句复读原文，也不再整段套固定的反应模板。**

- 引擎先从输入提炼一个短**锚点**（关键词短语，如「周报」「爬山」「接口」「WebSocket」），第一次在点评里用引号点一下，之后用「它 / 这个 / 这一块…」指代。除短锚点、数字与受保护字面量外，输出不会原样重现原文，也不会照抄较长的子句或限制句，始终围绕主题词说话。
- 每条输出由口语句池随机拼装：开场钩子 → 多条互相独立的点评（通常 2~4 条，可穿插短爆发、高能感叹或反问）→ 收尾 punchline。同一轮不会重复用同一条模板，近期用过的开头、结尾、句子会尽量轮换，因此连续改写同一句话会得到不同变体。
- 常见限制（“不要改接口”“只分析不改代码”“不要提交”“别太长”等）会按预设句池**同义转述**，例如接口会用“对外那套约定 / API 的壳”类说法，只分析会用“当顾问不当修理工”类说法，嫌太长会用“过犹不及 / 别加戏”类说法。识别到的数字会自然提及一次。
- URL、反引号内的 `代码`、引号内的话等**受保护字面量**会原样保留且只出现一次。
- 中英混合句按中文为主处理（主题词优先取中文关键词）；纯英文输入走英文句池。空串、纯空白、纯标点或控制字符有安全兜底，不抛异常。
- 词库在 `lib/corpus/xqcflavor.json`（数据形状与质量口径见 `lib/corpus/FLAVOR_SCHEMA.md`），自然化层在 `lib/xqc_flavor.py`。`lib/xqc_engine.py` 的公共入口 `rewrite()` 默认委托给自然化层；上游移植的规则函数保留作底层函数兼容测试与异常兜底，不是默认输出路径。

## 产物在哪

以下路径均相对**项目目录（脚本所在目录）**：

| 路径 | 内容 |
| --- | --- |
| `records/history.jsonl` | 每行一条 JSON：`id`、`time`、`kind`（rewrite/undo/error）、`source`（hotkey/cli/cli-text）、`original` 原文、`output` xQc 风格产物、`applied` 是否写回成功、`message`、`target`（进程/控件概况）、`via`、`elapsed_ms` 等 |
| `logs/daemon.log` | 守护进程事件日志（只记事件、目标概况与错误，**不把正文写进日志**） |
| `logs/daemon.pid`、`logs/daemon.state.json` | 守护进程状态文件（pid、启动时间、热键、最后事件时间等） |
| `exports/xqc-*.txt` | `python xqc.py --export [N]` 导出的纯文本 |
| `lib/corpus/` | 上游 MIT 词库与许可声明、本项目自然化句池及契约 |

查看最近产物：`python xqc.py --list 10`；导出：`python xqc.py --export 50`。文本模式、`--dry` 预览和写回失败自动回滚等不会改动输入框的情况，记录里 `applied` 为 `false`，可结合 `message` 区分。

## 适配原理（如何适配多种输入框）

`lib/winfocus.py` 用 Windows UI Automation 找**真正带键盘焦点**的编辑节点。在 Chromium / Electron 环境中，`GetFocusedControl()` 经常只返回无焦点的 Pane，因此脚本遍历当前前台窗口的 UIA 树，取 `HasKeyboardFocus=True` 的节点，并识别两类输入区：

- `<textarea>` / `<input>` / Win32 Edit / RichEdit → `EditControl`，有 ValuePattern 和 TextPattern；
- `contenteditable` 编辑区（网页 AI 聊天框、Discord、Slack 等）→ `GroupControl` / `Pane`，通常**只有 TextPattern**（要 `GetPattern(PatternId.TextPattern)` 取）。

写入策略在 `lib/adapters.py` 与 `lib/inject.py`：

- 在 Chromium / Electron 系输入框里，`ValuePattern.SetValue` 只改 DOM 属性、**不触发 input 事件**，React/Vue 受控表单的状态不更新。所以浏览器类目标一律走**真实粘贴**：备份剪贴板中的文本类内容 → 放入改写结果 → `SendInput` 发 `Ctrl+A`、`Ctrl+V` → 等待并回读一致 → 恢复剪贴板。
- 原生 Win32 Edit（记事本、经典对话框等）优先 `ValuePattern.SetValue`，并回读校验。
- 写入前校验**目标窗口仍在系统前台**，避免把文字贴到别的窗口。
- 写后**回读校验**；不一致就尝试把原文放回去并报错（`applied:false`）。
- 密码框（`IsPassword`）与只读框不碰；整页只读 Document 不当输入框。

## 已验证的行为

以下桌面集成行为已在 **Windows 11 + Tabbit Browser（Chromium）** 环境中，配合 `tests/fixtures/input_test.html`（包含 `<textarea>`、`contenteditable`、`<input>` 三种控件，并监听 `input` 事件计数）核对；自动测试已在发布副本中重新运行。

| 场景 | 结果 |
| --- | --- |
| CLI 文本模式 / `--stdin` / `--text` / `xqc.bat` | 输出 xQc 风格并写入 `records/history.jsonl` |
| Tabbit `<textarea>`：真实鼠标聚焦 → UIA 定位到 EditControl（Value+Text）→ `python xqc.py` 写回 | ✓ 回读一致；页面 `input` 事件计数增加；`--undo` 恢复原文；剪贴板内容前后不变 |
| Tabbit `<input>`：真实聚焦 → 写回、回读、恢复 | ✓ 同上 |
| Tabbit `contenteditable`（模拟聊天框）：UIA 定位到获焦的 GroupControl（仅 TextPattern）→ 读/写回/恢复 | ✓ 回读一致；页面 `input` 事件计数增加；剪贴板内容前后不变 |
| 守护进程 `daemon`：注册 Ctrl+Alt+X/Z/Q，热键真实触发 | ✓ Ctrl+Alt+X 改写并回读确认；Ctrl+Alt+Z 恢复原文；Ctrl+Alt+Q 优雅退出 |
| 开关提示：无参数运行 `xqc.bat` 两次 | ✓ 第一次显示 `已开启…运行中 pid`，第二次显示 `已关闭…不再起作用`；键盘热键与托盘菜单也验证过开/关 |
| 托盘与气泡 | ✓ 运行时出现绿色⚡图标，右键菜单含状态、改写、撤销、打开记录文件夹、关闭守护；开启、改写成功、失败（焦点不在输入框）、撤销成功、关闭均有气泡；关闭后图标消失 |
| 自动测试：质量验收（`tests/test_quality.py`） | ✓ 21 项通过：不复读原文/整句、主题锚点、限制句转述、受保护字面量、低重复、英文与异常输入、状态隔离 |
| 自动测试：引擎契约（`tests/test_engine.py`） | ✓ 28 项通过：公共入口验收契约、底层规则函数兼容、状态与随机性隔离 |
| 自动测试：核心流程（`tests/test_core.py`） | ✓ 9 项通过：成功、预览、写回失败恢复、焦点不在输入框、空草稿、引擎异常、多变体、文本归一、导出 |
| 自动测试：启停托盘（`tests/test_ctl.py`） | ✓ 12 项通过：运行/停止格式、状态 pid 匹配、状态文件原子写、开关语义、热键退出码、托盘图标生成 |

自动测试共 **70 项**，全部通过：质量验收 21、引擎契约 28、核心流程 9、启停托盘 12。重跑命令：

```bat
python -m unittest discover -s tests
```

## 已知边界

- **这是离线规则引擎，不是大模型。** 自然化点评层靠关键词表、正则、短句匹配和随机句池拼装文本，不理解语义、不验证事实、不做通用摘要或推理。锚点和限制句转述可能抓错重点、忽略细微约束，或给出与任务无关、夸张的吐槽；输出仅供风格化娱乐，发送前请自行检查。
- **输出取舍有限。** 正常路径围绕短锚点、识别到的数字、受保护字面量和预设限制类别展开，并未保留输入的全部信息；较长需求或领域性很强的内容可能只覆盖其中一两个点，而不是逐条回应。
- **QQ / 微信 / 其他网页 AI 客户端未逐一真机实测。** 已实测的是同类型控件：Chromium 的 `<textarea>` / `<input>`（EditControl）与仅支持 TextPattern 的 `contenteditable`。如果某客户端把输入区暴露成完全不同的控件（如某些自绘窗口、旧版 DirectUI），UIA 找不到时脚本会停下并提示“当前焦点不在可编辑输入框上”，不会乱粘贴。可先运行 `python xqc.py --inspect` 查看识别结果。
- **写回可能被拦截或失焦。** 部分应用（安全软件、终端、密码框等）会拦截模拟粘贴；焦点在操作期间切走、输入框只读或切换到其他控件也会导致写入失败。回读不一致时脚本尝试恢复原文并在记录中写入 `applied:false` 与原因，但恢复本身同样受目标窗口是否仍在前台、是否接受粘贴等条件影响，极端情况下可能需要手动恢复草稿。
- **撤销与恢复有前提。** `Ctrl+Alt+Z` / `--undo` 只针对最近一次实际写回的产物，并且仅当对应输入框当前文字仍等于该产物时才恢复；若之后又编辑过，或焦点已不在同一输入框，脚本不会覆盖当前内容。恢复依赖本地 `records/history.jsonl`，清空记录后无法再从历史撤销。
- **剪贴板是共享资源。** 浏览器/Electron 路径会临时接管剪贴板并在完成后尝试恢复，备份优先覆盖文本、HTML、RTF 等文本类格式，不保证保留所有自定义剪贴板格式；剪贴板管理器、远程桌面或同步工具可能造成干扰。
- **平台与依赖边界。** 目标是 Windows 10/11 + Python 3.12；UI Automation、全局热键与 `SendInput` 均为 Windows 机制，其他系统未验证。`pystray` / Pillow 缺失时没有托盘与气泡（见上文）；其他依赖或 Python 版本不匹配时运行可能失败。
- **记录含正文。** `records/history.jsonl` 与 `exports/` 会保存原文和改写产物，属于本地敏感数据，分享或提交前请自行脱敏；`.gitignore` 已排除这些运行目录、日志、缓存和本地参考目录。`logs/daemon.log` 不写正文，但会记录事件与目标概况。

## 目录结构

```text
xqc-style/
├─ xqc.py                 命令行入口（改当前输入框 / 文本模式 / daemon / inspect / list / export / undo）
├─ xqc.bat                命令行启动器，无参数双击为开↔关
├─ 启动热键守护.bat        后台启动热键守护进程
├─ requirements.txt
├─ README.md
├─ LICENSE                本项目 MIT 许可
├─ THIRD_PARTY_NOTICES.md 上游归属、许可与非官方声明
├─ .gitignore             排除运行产物、缓存与本地目录
├─ lib/
│  ├─ xqc_engine.py       规则引擎：公共 rewrite() 委托自然化层；含上游 engine.js 的纯 Python 移植函数
│  ├─ xqc_flavor.py       自然化点评层：锚点、限制转述、句池拼装、去重
│  ├─ xqc_store.py        记录/日志/导出落盘（项目目录相对路径）
│  ├─ winfocus.py         UIA 焦点输入框定位与读取
│  ├─ inject.py           剪贴板备份/恢复 + SendInput 真实粘贴
│  ├─ adapters.py         读草稿/写回/回读校验/恢复的统一策略
│  ├─ core.py             单次改写流程（读→改写→写回→校验→记录）
│  ├─ daemon.py           原生 RegisterHotKey 常驻守护进程
│  ├─ ctl.py              守护进程启停、单实例与状态
│  ├─ tray.py             系统托盘图标与气泡（可选增强）
│  └─ corpus/
│     ├─ xqcflavor.json   自然化层口语句池（本项目维护）
│     ├─ FLAVOR_SCHEMA.md 句池数据结构与质量契约
│     ├─ literals.json    上游规则引擎字面量（MIT）
│     ├─ scenes.json      上游场景语料（MIT）
│     ├─ voice.json       上游语音片段语料（MIT）
│     └─ NOTICE.txt       上游完整 MIT 许可与归属声明
└─ tests/
   ├─ test_quality.py     质量验收（21 项）
   ├─ test_engine.py      引擎契约（28 项）
   ├─ test_core.py        核心流程（9 项）
   ├─ test_ctl.py         启停托盘（12 项）
   ├─ _quality_metrics.py 测试用客观指标
   └─ fixtures/
      └─ input_test.html  三种 Web 输入控件夹具
```

运行时才会生成 `records/history.jsonl`、`logs/`、`exports/`；发布包与版本库默认不包含它们。

## 依赖与许可

- **运行环境**：Windows 10/11，Python 3.12（桌面集成验证在 Windows 11 完成）。
- **Python 依赖**（见 `requirements.txt`）：`uiautomation>=2.0.29`、`pywin32>=311`、`psutil>=7.2`、`pystray>=0.19`、`Pillow>=10`。其中 `pystray` + Pillow 仅用于托盘和气泡，缺失时守护进程仍可开关与改写。安装：`python -m pip install -r requirements.txt`。
- **本项目许可**：MIT，Copyright (c) 2026 xqc-style contributors，全文见 [`LICENSE`](LICENSE)。
- **上游许可与归属**：规则引擎的纯 Python 移植及词库/语料参考并移植自 GZT2023/xQcify-for-dsh（MIT，Copyright (c) 2026 wishlessable and contributors），按 MIT 随本项目分发；完整上游许可原文见 [`lib/corpus/NOTICE.txt`](lib/corpus/NOTICE.txt)，归属与上游来源说明见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
- **非官方声明**：xqc-style 是独立的非官方社区项目，与 xQc 或 OpenAI 无关联。

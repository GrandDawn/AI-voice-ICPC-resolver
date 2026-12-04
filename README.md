# AI-resolver：ICPC 滚榜 AI 语音（Qwen3-TTS）

> [!WARNING]
> **本项目完全由 AI（vibe-coding）生成，未经大规模测试。**
> 现场使用前请务必用你所在赛区的数据完整跑一遍（含 --dump-steps、试播与彩排），
> 并对播报顺序、罚时、题区位置做人工核对。作者不对现场事故负责。

把官方 [ICPC Tools Resolver](https://github.com/icpctools/icpctools) 的滚榜过程配上 AI 合成语音：
**开演前**用 Qwen3-TTS 零样本克隆把整场播报预合成成 wav，**现场**只播文件、不跑模型。

> 当前进度：**P0–P2 已完成**（XML → 播报脚本 → 预合成 wav + manifest）。
> **P3 待做**：改 Java resolver 挂语音，方案与挂载点已勘定，见 [docs/P3-集成说明.md](docs/P3-集成说明.md)。
> 立项前的先例核查与差异化结论见 [docs/差异化评估.md](docs/差异化评估.md)，本轮拍板见 [docs/决策记录.md](docs/决策记录.md)。

---

## 5 分钟跑通（不需要 GPU、不需要模型）

```bash
python -m ai_resolver all --xml examples/sample_contest.xml --out build --backend fake
python -m ai_resolver play --build build --dry-run      # 只看时间轴
```

输出：

```
build/
├── script.json      # 播报脚本（cue + 文本 + 槽位）
├── manifest.json    # 给 Java 侧的契约：每段音频路径 + 时长
└── cache/<key>/v0.wav, v1.wav
```

第二次跑同样输入会 100% 命中缓存（`生成 0 段 / 命中缓存 64 段`），这就是 R4 的「音频冻结」。

## 输入文件：ICPC Tools 的 XML

输入就是 **ICPC Resolver 能直接打开的那个 XML**（`<contest>` + `<info>/<problem>/<team>/<run>`），
同一份文件既喂给 Java resolver，也喂给本项目的 Python 侧。格式与坑见 [docs/XML格式.md](docs/XML格式.md)。

2.4.727 时代的旧文件（如 `test.xml`）在新版 resolver 上跑不起来，**不是格式被废弃**，
而是缺 `<timestamp>` 等字段——用迁移工具补齐即可：

```bash
python tools/migrate_legacy_xml.py test.xml test_v2.xml
```

实测（resolver 2.8.1474）：迁移后的 `test_v2.xml` 输出
`1 awards assigned / 83 pending submissions / Total pauses: 36`，
且 Python 侧算出的「待揭晓提交」同样是 83 条。

## 换成真实 Qwen3-TTS（1.7B）

1. 装依赖（建议独立环境）：

```bash
pip install -U qwen-tts soundfile
```

2. 在 `config/default.json` 改 `tts` 段：

```json
"tts": {
  "backend": "qwen3-tts",
  "model": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
  "device": "cuda:0",
  "refAudio": "voice/ref_host.wav",
  "refText": "voice/ref_host.txt 里的原文",
  "language": "Chinese"
}
```

- `refAudio` + `refText` → **零样本克隆**（3 秒参考音频即可）；音频需有授权（R6 已确认可解决）。
- 想用内置音色就删掉 `refAudio/refText`，改 `"speaker": "Vivian"`（9 个内置音色之一，需 CustomVoice 权重）。
- `"device": "cpu"` 也能跑（R8 保留 CPU 接口），只是慢；现场只用预合成产物，不影响演出。

3. 合成：

```bash
python -m ai_resolver all --xml your_contest.xml --out build --backend qwen3-tts --variants 2
```

> 建议：赛前 1 天跑完、人工逐条听检、然后把 `build/` 打进 U 盘（R1：现场零推理）。
> 想换一批采样只要加 `--force`。

### 本机实测（CPU 跑 1.7B）

| 项 | 实测值 |
|---|---|
| 单句耗时（Chrome 8 核 / bf16） | **23–48s**，均值约 27s |
| 首次调用额外开销 | ~50s（加载 `model.safetensors` 3.8GB + 提取参考音频音色） |
| 显存/内存 | bf16 约 4GB 常驻（fp32 要 7.7GB，32G 内存会打 swap，所以 `auto` 在 CPU 上默认 bf16） |
| 一场 219 句 × 2 变体 | **约 3–4 小时**；`--variants 1` 减半 |

想要更快的三条路：① 换 CUDA 机器（`--device cuda:0`，同参数快一个数量级）；
② `--variants 1`；③ 只给「必说」的段落合成（`speakNoNewSub` / `speakZoneEnd` 关掉能少一大截）。

调试用参数：

```bash
# 只合成前 3 条不同语句，跑通链路（产物不完整，manifest 里会标 partial=true）
python -m ai_resolver synth --build build --backend qwen3-tts --variants 1 --limit 3
# 指定精度/设备
python -m ai_resolver synth --build build --backend qwen3-tts --device cpu --dtype bfloat16
```

> 两个环境坑（已在代码里兜底）：
> ① `qwen_tts` 会经 librosa 拉起 numba，numba 在**不可写的 TEMP** 下会**卡死而不是报错**——
> 代码会先设 `NUMBA_CACHE_DIR=build/numba-cache`。
> ② transformers 的 `Setting pad_token_id to eos_token_id` 是 stderr 噪音，不影响结果。

## 完整运行：带语音的滚榜（P3）

> 📘 **只想照着敲命令**：看 [docs/运行指南.md](docs/运行指南.md)（含三步合成、手动/自动开演、常见报错）。
> 下面这节讲的是原理与两套清单的对应关系。

前置：JDK 17+、官方 resolver 发布包解到 `vendor/release/resolver/`（脚本会检查）。

> ⚠️ **最重要的规则**：`--audio-manifest` 必须和生成它的那份 `steps.tsv` 用**同一组 flag**。
> 带 `--singleStep` 和不带的步骤编号不同（720 步 vs 1020 步），用错清单会导致大部分语音不响。

### 一键流程（单步 / 手动，推荐彩排用）

```cmd
chcp 65001
cd /d "<项目目录>"

:: ① 编译 Java 补丁（overlay；改了 Java 才需要重跑）
powershell -ExecutionPolicy Bypass -File tools\build_resolver_overlay.ps1

:: ② 两趟 dump：第一趟算出「哪些队伍要单独播题区」，第二趟带上它
java -Dfile.encoding=UTF-8 -cp "build\p3\classes;vendor\release\resolver\lib\*" org.icpc.tools.resolver.Resolver "contest.xml" --singleStep 10000 --dump-steps build\steps-p1.tsv
python -m ai_resolver zone-beats --xml "contest.xml" --steps build\steps-p1.tsv --out build\zone-beats.txt
java -Dfile.encoding=UTF-8 -cp "build\p3\classes;vendor\release\resolver\lib\*" org.icpc.tools.resolver.Resolver "contest.xml" --singleStep 10000 --zone-beats build\zone-beats.txt --dump-steps build\ustc-steps-single.tsv

:: ③ 台词 → 预合成 → 对齐（只会补新增句子，已有音频按文本哈希复用）
python -m ai_resolver all --xml "contest.xml" --steps build\ustc-steps-single.tsv --out build --backend qwen3-tts --variants 2
python -m ai_resolver align --build build --steps build\ustc-steps-single.tsv

:: ④ 手动逐步开演（一次空格 = 一个动作 + 该动作的语音）
java -Dfile.encoding=UTF-8 -cp "build\p3\classes;vendor\release\resolver\lib\*" org.icpc.tools.resolver.Resolver "contest.xml" --singleStep 10000 --zone-beats build\zone-beats.txt --audio-manifest build\audio-cues.tsv
```

### 自动连播（hands-free）

在上面第 ④ 步的命令里加 `--auto-play`，启动后**按一次空格**开始，之后每步语音播完自动前进：

```cmd
set AUDIO_AUTO_GAP_MS=600
java -Dfile.encoding=UTF-8 -cp "build\p3\classes;vendor\release\resolver\lib\*" org.icpc.tools.resolver.Resolver "contest.xml" --singleStep 10000 --auto-play --zone-beats build\zone-beats.txt --audio-manifest build\audio-cues.tsv
```

| 参数 | 作用 |
|---|---|
| `--auto-play` | 每步语音播完自动前进（内部会绕过应用的 400ms 连点防抖） |
| `AUDIO_AUTO_GAP_MS` | 每步之后的静默毫秒数（默认 250；600 比较接近主持节奏） |
| `AUDIO_AUTO_GAP_MS=0` | 语音一结束立刻进入下一步 |

中途敲空格仍然是手动快进；想彻底停下就不要再触发前进（或直接关窗）。

### 不用 `--singleStep` 跑（用 resolver 自带的过渡动画）

步骤编号不同，**必须单独出一套清单**：

```cmd
java -Dfile.encoding=UTF-8 -cp "build\p3\classes;vendor\release\resolver\lib\*" org.icpc.tools.resolver.Resolver "contest.xml" --dump-steps build\steps-auto-p1.tsv
python -m ai_resolver zone-beats --xml "contest.xml" --steps build\steps-auto-p1.tsv --out build\zone-beats-auto.txt
java -Dfile.encoding=UTF-8 -cp "build\p3\classes;vendor\release\resolver\lib\*" org.icpc.tools.resolver.Resolver "contest.xml" --zone-beats build\zone-beats-auto.txt --dump-steps build\steps-auto.tsv
python -m ai_resolver prep --xml "contest.xml" --steps build\steps-auto.tsv --out build\auto
python -m ai_resolver synth --build build\auto --backend qwen3-tts --variants 2
python -m ai_resolver align --build build\auto --steps build\steps-auto.tsv
java -Dfile.encoding=UTF-8 -cp "build\p3\classes;vendor\release\resolver\lib\*" org.icpc.tools.resolver.Resolver "contest.xml" --zone-beats build\zone-beats-auto.txt --audio-manifest build\auto\audio-cues.tsv
```

### 两套清单对照表（别拿错）

| 跑法 | 步骤清单 | 题区清单 | 音频清单 |
|---|---|---|---|
| 手动 / 自动连播（带 `--singleStep`） | `build\ustc-steps-single.tsv` | `build\zone-beats.txt` | `build\audio-cues.tsv` |
| 不带 `--singleStep` | `build\steps-auto.tsv` | `build\zone-beats-auto.txt` | `build\auto\audio-cues.tsv` |

### 常见坑

| 现象 | 原因 |
|---|---|
| 大部分语音不响 | 清单和 `--singleStep` 不匹配（见上面的对照表） |
| `找不到或无法加载主类 .encoding=UTF-8` | PowerShell 把 `-Dxxx=yyy` 拆开了，写成 `java "-Dfile.encoding=UTF-8"` |
| 停顿编号对不上 | 忘了带 `--zone-beats`（它会多插 10 个题区停顿） |
| 改了模板后大量重新合成 | 抽签序列整体平移；想避免就固定种子或只改个别句子 |

演出时的键位（在原生基础上）：

| 键 | 行为 |
|---|---|
| 空格 | 平时 = 前进到下一个停顿；**正在播语音时 = 跳过这句**（不前进） |
| r / 0 / 1 / 2 | 回退 / 重开 / 快退 / 快进（原样，倒带不发声） |
| p | 原样（滚动暂停） |

分步说明与原理见 [docs/P3-集成说明.md](docs/P3-集成说明.md)。


## 队名读音（可选，但真数据里很需要）

中文 TTS 会把 `1`、`DemoTeam30`、`Example Player Name` 读成你意想不到的样子。用发音覆盖表治理：

```bash
python tools/team_pronounce.py --xml contest.xml \
    --write config/team_pronounce.json --with-suggestions
```

- 工具挑出「纯数字 / 纯拉丁 / 中英混排 / 带符号」的队名，生成草稿；
- `config/default.json` 的 `"teamPronounce"` 指向该文件（也可以直接内联成 `{队名: 念法}`）；
- **空字符串 = 保持原名**（不会把整句读成空白），所以草稿可以先留着、慢慢填；
- 纯数字队名默认给了 `一号队 / 六号队 / 四十二号队` 的建议，不想要就清空。

改完重新 `prep`：只有受影响的句子文本会变，音频按文本缓存，其余不用重合成。
队名里带 `（）`、`～`、`★` 这类符号的最好也在这里改成纯中文，否则会被 TTS 吞掉或读出怪声。

### 手动改发音表

直接编辑 `config/team_pronounce.json`（UTF-8 JSON），键是 XML 里 `<team><name>` 的**原文**，值是念法：

```json
{
  "1": "一号队",
  "DemoTeam30": "Demo 三十",
  "Example～(∠·ω< )⌒★先輩": "Example 先辈",
  "Example Player Name": ""
}
```

规则：

- **键必须与 XML 原文完全一致**（空格、大小写、全角符号都算），否则永远匹配不上；
- **值留空 = 保持原名**，把表当 TODO 用，不会读成空白；
- 值是**念法文本**，不是拼音：想断字就用空格（`U S T C P C`），数字写汉字（`二零二五`），别留 `（）《》！` 这类符号；
- 队名不在列表里也可以**自己加**；不想用文件就把 `config/default.json` 的 `"teamPronounce"` 改成内联对象。

改完检查一遍（能抓出「键写错/空格不一致」和「念法里还带符号」）：

```bash
python tools/team_pronounce.py --xml contest.xml --check
# [check] ⚠ 1 个键在 XML 里找不到对应队名：
#         'Demo Team 30'  → 是不是 'DemoTeam30' ?
```

然后 `prep` 看效果、`synth` 增量合成：

```bash
python -m ai_resolver prep --xml x.xml --out build     # 只改文本，秒级
python -m ai_resolver synth --build build --backend qwen3-tts --variants 2
```

> `--write` 是**合并**语义：重跑扫描只会补新队名，不会覆盖你手填的内容。

## 播报规则 ↔ 需求对应

| 需求 | 实现位置 | 说明 |
|---|---|---|
| 1 进入 N 题区 | `enter_zone` 模板 | 题区号单调，从全场最低题区开始 |
| 2 没新提交 | `no_new_sub_high` / `no_new_sub_low` | 0.85 / 0.15 概率分流（`templates.NO_NEW_SUB_LOW_PROBABILITY`） |
| 3 待揭晓提交 | `submission_pending*` | 「第一发」不用 attempt 句式，第 2 发起才说「第 N 发」 |
| 4 通过 | `accepted*` | |
| 5 未通过 + 回跳 | `rejected` + `ScriptBuilder._last_rejected_team` | 同一队下一发改用 `*_noname` 模板，**不重复队名** |
| 6 止步于 N 题区 | `zone_end` | 该队本次滚榜一发没过才说 |
| 7 奖项 | `resolver.build_award_events` | 首 A 必说；每个奖项首尾 `awardEdgeCount` 名必说；其余 50%（seed 固定可复现） |
| 2' 停顿揭晓 + 播完停 1s | `Cue.pre` / `Cue.reveal` / `postGapMs` | `pre` 播完才揭晓，`reveal` 报结果，之后静默 1s |

## 目录

```
ai_resolver/
├── model.py       数据模型（Contest / RollEvent / Cue / Utterance）
├── xml_loader.py  XML → 模型（格式见 docs/XML格式.md）
├── scoring.py     ICPC 罚时、排名、首A、默认奖项
├── resolver.py    滚榜顺序 → RollEvent 序列（含奖项概率策略）
├── templates.py   模板注册表：槽位 + 变体 + 权重（可外部 JSON 扩展）
├── script_gen.py  RollEvent → 播报 cue（含「不重复队名」状态机）
├── tts.py         FakeBackend / QwenBackend（延迟导入，支持 CPU）
├── synth.py       预合成、缓存、manifest
└── cli.py         prep / synth / all / play / verify

tools/
├── migrate_legacy_xml.py   legacy XML → 新版 resolver 可跑（补 timestamp 等）
└── java/Probe.java         诊断：用指定版本 contestModel.jar 解析 XML 并打印状态
```

## 命令行

| 命令 | 作用 |
|---|---|
| `prep` | XML → `build/script.json` |
| `synth` | `script.json` → wav + `build/manifest.json` |
| `all` | prep + synth |
| `play` | 按时间轴试播（`--dry-run` 只打印） |
| `verify` | P3 用：与 Java `--dump-steps` 产物对账 |

## 扩展播报内容（不用改代码）

在 `config/templates_extra.json` 里加变体：

```json
{
  "submission_pending": { "variants": ["{team}交了一发{letter}题，能不能过？"] },
  "accepted": { "variants": ["过了！{letter}题通过"] }
}
```

再把 `config/default.json` 的 `"templatesExtra"` 指向它。

## 已知限制

- 滚榜顺序是**本仓库自己的实现**，与官方 resolver 的 `ResolverLogic` 不保证逐步一致；P3 用 `--dump-steps` 对账，不一致就以 Java 侧为准重新合成（音频按文本缓存，重生成很便宜）。
- 中文读音只做了「数字→汉字」；英文队名、生僻字、破音字按 R3 先跳过，`normalize.pronounce_team` 预留了覆盖表。
- 奖项播报目前跟在滚榜之后连续播，没有单独的颁奖画面时序。

## 测试

```bash
python -m unittest discover -s tests -v     # 24 个用例，纯标准库
```

---

## 仓库里有什么 / 没什么

**有**：Python 流水线（`ai_resolver/`）、Java overlay 源码（`vendor/icpctools-main` 里的补丁点由
`tools/build_resolver_overlay.ps1` 编译）、离线工具（`tools/`）、配置（`config/`）、
文档（`docs/`）、单测（`tests/`）、示例数据（`examples/sample_contest.xml`）。

**没有（需自行准备）**：

| 内容 | 说明 |
|---|---|
| 比赛数据 `*.xml` | 含真实队伍/选手信息，不入库；用你赛区的导出即可 |
| `vendor/` | ICPC Tools 官方源码与发行包，按 [docs/P3-集成说明.md](docs/P3-集成说明.md) 下载 |
| `model/` | Qwen3-TTS 权重（十几 GB），自行下载 |
| `build/`、`logs/` | 生成物与现场日志 |

所有文档与脚本只使用**相对路径**，克隆后直接在当前目录执行即可。

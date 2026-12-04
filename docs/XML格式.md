# 滚榜输入 XML 格式：2.4 → 2.8 的差异、迁移规则与字段表

## 0. 一句话结论

**XML 解析器本身没变**（`XMLFeedParser.java` 在 `v2.4.727` 与 `main` 之间逐字节相同），
变的是**下游时间模型和必填校验**：新版要求每条 `<run>` 有**绝对时间戳 `<timestamp>`**，
否则 `Judgement.getProperties()` 会 NPE；同时 `state` 必须是 final，否则 resolver 直接 `exit(1)`。

所以 `test.xml` 在新版「跑不起来」不是格式被废弃，而是**缺字段**。
仓库里的 `tools/migrate_legacy_xml.py` 就是补齐这些字段的工具，产物 `test_v2.xml` 已在
**ICPC Resolver 2.8.1474** 上实测跑通。

---

## 1. 诊断过程（可复现）

### 1.1 对照源码

```bash
# 逐字节相同
git diff --no-index vendor/icpctools-2.4.727/.../feed/XMLFeedParser.java \
                    vendor/icpctools-main/.../feed/XMLFeedParser.java     # → 无差异
```

变化的是（`git diff --numstat` 行数：新增/删除）：

| 文件 | 2.4.727 → main |
|---|---|
| `feed/RelativeTime.java` | 17 / 14（`int` → `Long`，`format` 只剩带毫秒的 `H:MM:SS.mmm`） |
| `internal/Contest.java` | 300 / 215（新增 `validate()` 必填项、state 体系） |
| `internal/Info.java` | 126 / 92（`duration`/`freezeDuration` 改为 `Long`） |
| `feed/DiskContestSource.java` | 510 / 122 |
| `Resolver/.../Resolver.java` | 409 / 270（新增 `state.isFinal()` / 未判题 硬校验） |

### 1.2 用探针跑原文件（`tools/java/Probe.java`）

```bash
curl -k -L -o resolver.zip https://github.com/icpctools/icpctools/releases/download/v2.8.1474/resolver-2.8.1474.zip
# 解开后：
javac -encoding UTF-8 -cp lib/contestModel.jar -d out tools/java/Probe.java
java -cp "lib/contestModel.jar;out" Probe test.xml
```

`test.xml` 的报错（节选）：

```
Invalid time: 507000 / null
Invalid time: 971000 / null
...
java.lang.NullPointerException ... at org.icpc.tools.contest.model.internal.Judgement.getProperties(Judgement.java:178)
```

原因链：

1. legacy `<run>` 只写 `<time>507</time>`（相对秒）。解析器把它写成 `contest_time`
   （`0:08:27.000`），但**不写绝对时间**；
2. 新版 `Judgement.startTime` 是 `Long`，`getProperties()` 里 `if (startTime != Long.MIN_VALUE)`
   直接拆箱 → null 就是 NPE；
3. `Resolver.loadFromSource()` 还有两道硬闸：
   - `if (!test && !contest.getState().isFinal()) exit(1)`
   - 有未判题提交 → `exit(1)`
   `state` 要变 final，必须有 `startTime + duration`，即 `<info>` 的字段**必须能解析**。

### 1.3 迁移后再跑真实 resolver

```bash
python tools/migrate_legacy_xml.py test.xml test_v2.xml
java -cp "resolver/lib/*" org.icpc.tools.resolver.Resolver test_v2.xml
```

实测输出（2.8.1474）：

```
--- ICPC Resolver (2.8.1474) ---
Log: logs\resolver_26.11.29_11.12.58.log
1 awards assigned
Resolving 83 pending submissions out of the 193 total submissions in the contest...
Done resolving in 640 ms
  Playback time: 4m 6s
  Total pauses: 36
```

三个数字同时对上了 Python 侧：

| 指标 | Java resolver | Python |
|---|---|---|
| 封榜待揭晓提交 | `83 pending submissions` | `hidden == True` 的 83 条 |
| 奖项 | `1 awards assigned` | `award` 事件 1 个（`<finalized last-gold=1>`） |
| 总提交 | `193 total` | 193 |

---

## 2. 迁移规则（`tools/migrate_legacy_xml.py`）

| # | 补什么 | 为什么 | 影响 |
|---|---|---|---|
| 1 | 每个 `<run>` 补 `<timestamp>` = `starttime + time` | 新版必须有绝对时间 | **必需**，否则 NPE |
| 2 | `<judgement>` 补 `<name>` | `Contest.validate()` 必填 | 只影响 WARNING |
| 3 | `<problem>` 补 `<test_data_count>` | 同上 | 只影响 WARNING |
| 4 | `<run>` 补 `<language>`（取唯一的 `<language><name>`） | 同上 | 只影响 WARNING |

```bash
python tools/migrate_legacy_xml.py test.xml test_v2.xml            # 全量修补
python tools/migrate_legacy_xml.py test.xml out.xml --no-extras    # 只补 timestamp
python tools/migrate_legacy_xml.py test.xml out.xml --start 1700000000.0   # 覆盖起始时间
```

迁移后 `java ... Probe test_v2.xml` 应为：

```
teams = 62   problems = 6   submissions = 193   awards = 1
state.final = true   unjudged = 0   validate = null
```

> `test_v2.xml` 留在仓库根目录作为「迁移前后对照」的样本；正式产物建议放 `build/`。

---

## 3. 字段表（本项目读的字段）

### `<info>`

| 元素 | 说明 |
|---|---|
| `<length>` | 比赛时长，**H:MM:SS**（`279:00:00` 是 279 小时，不是分钟） |
| `<scoreboard-freeze-length>` | 封榜时长；**封榜时刻 = length − freeze-length** |
| `<penalty>` | 每次罚时（分钟），默认 20 |
| `<starttime>` | 开始时间，epoch 秒（可带小数） |
| `<title>` / `<short-title>` | 赛事名 |
| `<contest-id>` | contest id |

### `<judgement>`

`<acronym>`（AC/WA/TL/…）、`<solved>`（true 即算通过）、`<penalty>`、`<name>`。
**取哪些缩写算「通过」由这里决定**：`solved_statuses = {acronym | solved=true}`。

### `<problem>`

`<id>`（提交里引用它）、`<letter>`（播报用的题号字母）、`<name>`、`<test_data_count>`。

### `<team>`

`<id>`、`<name>`（播报队名）、`<university>`、`<external-id>`、`<region>`。

### `<run>`

| 元素 | 说明 |
|---|---|
| `<id>` | 提交 id |
| `<problem>` | 题目 **id**（不是字母） |
| `<team>` | 队伍 id |
| `<time>` | 相对时间（**秒**，legacy） |
| `<timestamp>` | 绝对时间（epoch 秒，**新版必需**） |
| `<judged>` | true/false；false = 未判题（resolver 需 test 模式） |
| `<result>` | AC / WA / TL / … |
| `<language>` | 语言名，必须匹配 `<language><name>` |

### `<finalized>`

`<last-gold>` / `<last-silver>` / `<last-bronze>`（**名次线**，不是人数）、`<first-to-solve>`、`<time>`、`<timestamp>`。

换算：`gold = last-gold`，`silver = last-silver − last-gold`，`bronze = last-bronze − last-silver`。

### `<award>`（可选，显式奖项）

`<id>`、`<citation>`（播报名）、`<teamId>`（可多个，顺序即奖项内名次）、`<show>`。

---

## 4. Python 侧口径（与 Java 对齐的点）

| 概念 | 实现 | 与 Java 对齐依据 |
|---|---|---|
| 封榜时刻 | `Contest.freeze_ms = duration_ms - freeze_duration_ms` | `Contest.getDuration() - getFreezeDuration()` |
| 「待揭晓」提交 | `Contest.hidden(s)`：`judged=False` 或 `time_ms >= freeze_ms` | `83 pending submissions` |
| 通过与否 | `Contest.is_solved(s)`：`status ∈ solved_statuses` | `<judgement solved>` |
| 罚时 | `AC 时刻 + 20min × 之前同题非 AC 数`，20 取自 `<info><penalty>` | `Info.penalty_time` |
| 排序 | 过题数↓ → 罚时↑ → 最后 AC↑ → 队名↑ | ICPC 标准 |
| 奖项 | 显式 `<award>` → 否则 `<finalized>` 名次线 → 否则兜底 | `AwardUtil` |

裁判口径与 Java 一致这件事，已在 `test_v2.xml` 上逐项核对（§1.3 表）。

---

## 5. 仍然存在的差异（P3 前必须知道）

- Java 的 `Total pauses: 36` 与「83 条待揭晓提交」不是 1:1 —— **pause 是主持人点击的节点，
  一次 pause 之间会跑若干个 DelayStep 和若干条揭晓**。所以 manifest 的主键要从 `pauseIndex`
  改成 `stepIndex`，对齐方案见 [P3-集成说明 §2.2](P3-集成说明.md)。
- Python 的题区推进（`enter_zone`）是「最终过题数」推导；Java 的题区来自 `ResolverLogic`
  的内部状态，边界情况（同题数不同罚时）可能略有出入，靠 `--dump-steps` 对账。

# memory-admission-gate（记忆准入裁判）

## 1. 项目介绍

给一群 Agent 共享记忆时，最怕"什么都被写进去"——垃圾记忆污染后续推理。本项目实现一个**受治理的记忆准入系统**：每个记忆域（scope）有明确的用途声明，由一个独立的 judge 从"用途相关性、来源可信度、置信度、冲突度"四个维度对候选记忆打分，达到阈值才准入；被拒条目不删除，永久留存以供审计。灵感来自 Hacker News 上的 Show HN:[Cross-platform governed memory for a fleet of agents](https://news.ycombinator.com/item?id=49807583)（github.com/oren198/Strata），但代码完全用 Python 标准库独立重写，聚焦"准入裁决"这一个能力。

## 2. 核心架构

- **Scope（记忆域）**：`name + purpose + threshold`，用途声明会被切成 token 作为相关性基准。
- **PurposeScorer（评分器）**：用途相关性（权重 0.55）+ 来源可信度（0.25）+ 置信度（0.20）；来源可信度 `human > peer > tool > self`。
- **ConflictDetector（冲突检测）**：内容高度重合但否定语气相反的候选，判定为"推翻既有信念"，直接拒绝。
- **ScopeJudge（裁判）**：组合评分与冲突信号，给出 admit/decline 及人类可读的理由。
- **GovernedMemory（治理库）**：管理多域、准入、拒绝留存、审计日志、策略预审（置信度下限/来源白名单/容量上限/强制标签）、JSON 快照导出。
- **GovernancePolicy（治理策略）**：judge 评分前的硬性规则闸门。

## 3. 目录结构

```
memory-admission-gate/
├── src/memory_gate.py        # 核心实现（356 行，零第三方依赖）
├── tests/test_memory_gate.py # 20 项 unittest 断言
├── tests/make_screenshots.py # 截图脚本（微软雅黑渲染中文）
├── screenshots/              # 真实运行截图（01-tests.png / 02-demo.png）
├── README.md
└── .gitignore
```

## 4. 运行过程（真实实测输出）

```bash
# 运行单元测试
python -m unittest discover -s tests -v
# Ran 20 tests in 0.001s
# OK

# 运行内置演示
python src/memory_gate.py --demo
```

实测演示输出：

```
================================================================
 memory-admission-gate · 受治理的 Agent 记忆准入演示
================================================================

[1] 提交候选记忆（judge 门控准入）
  [准入] 用户偏好深色主题和蓝色按钮
         评分=0.656  理由=用途相关=0.41 来源可信=1.00 -> 达到阈值 0.35
  [拒绝] 今天的咖啡机坏了
         评分=0.175  理由=综合评分 0.17 低于阈值 0.35
  [准入] 昨晚数据库宕机并触发报警，已回滚
         评分=0.497  理由=用途相关=0.29 来源可信=0.60 -> 达到阈值 0.4
  [拒绝] 数据库没有宕机，服务一直正常
         评分=0.315  理由=综合评分 0.32 低于阈值 0.4
  [准入] 用户喜欢用中文交流
         评分=0.512  理由=用途相关=0.17 来源可信=1.00 -> 达到阈值 0.35

[2] 查询 preferences 域当前信念（按评分排序）
  [0c13b621] 用户偏好深色主题和蓝色按钮 (来源=human, 置信=0.90, 评分=0.66)
  [8f0eaad9] 用户喜欢用中文交流 (来源=human, 置信=0.85, 评分=0.51)

[3] 被拒条目留存（可审计）
  [拒绝] scope=preferences 评分=0.175 冲突=0
  [拒绝] scope=incidents 评分=0.315 冲突=0

[4] 统计
  记忆域=2 准入=3 拒绝=2 决策=5 准入率=60%

演示完成。
```

重新生成截图（需要带 PIL 的解释器）：

```bash
C:/Users/mayuzhou/.workbuddy/binaries/python/envs/default/Scripts/python.exe tests/make_screenshots.py
```

## 5. 截图说明

- `screenshots/01-tests.png`：20 项 unittest 全部通过的彩色终端渲染。
- `screenshots/02-demo.png`：`--demo` 的完整准入/拒绝/查询/统计输出。
- 截图均用微软雅黑（`C:/Windows/Fonts/msyh.ttc`）渲染，中文无方块。

## 6. 与参考项目的差距 + 许可

参考项目 [Strata](https://news.ycombinator.com/item?id=49807583) 是 Rust + 前端的跨平台系统，支持真实 LLM 做 judge、多平台记忆同步、对抗测试集。**本项目的差距**：judge 是确定性的评分函数而非 LLM；不做跨平台存储与真实持久化（进程内内存）；冲突检测基于 token 重合 + 语气，非语义向量。它定位为"准入裁决"的最小可运行教学实现，便于理解治理记忆的核心机制。

**许可**：MIT License。

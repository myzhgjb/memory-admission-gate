"""memory-admission-gate —— 受治理的 Agent 记忆准入系统。

灵感来自 Hacker News 上的 Show HN: Cross-platform governed memory for a fleet
of agents (github.com/oren198/Strata)：每个记忆域(scope)由一个独立的 judge 把关，
候选记忆被接受(admit)或拒绝(decline)，理由被记录，被拒条目也保留以供审计。

本实现用纯 Python 标准库重写了一个功能聚焦的"记忆准入裁判"：
  - 多记忆域隔离，每个域有明确的 purpose（用途声明）
  - judge 从用途相关性、来源可信度、置信度、重复度四个维度打分
  - 冲突检测（新记忆与既有信念矛盾时拒绝或降权）
  - 拒绝条目永久留存，任何决策都有可追溯的审计记录
  - 支持查询"当前相信什么 / 拒绝了什么及原因"

零第三方依赖，Windows + Python 3.13 可直接运行。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from dataclasses import dataclass, field, asdict
from typing import Iterable

# 中文按单字切分、英文数字按词切分——否则中文会被整体忽略（踩坑记录）
TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
STOPWORDS = {"的", "了", "和", "是", "在", "有", "与", "及", "为", "the", "a", "of", "to", "and"}

# 来源可信度基线：agent 自述 < 工具观测 < 人工确认
SOURCE_TRUST = {"self": 0.3, "tool": 0.6, "human": 1.0, "peer": 0.5}

# 冲突信号词：同时出现肯定与否定视为潜在矛盾
NEGATORS = ("没有", "不", "没", "无", "非", "never", "not", "disable", "off")
AFFIRMERS = ("启用", "开启", "正常", "成功", "yes", "on", "enable", "true")


def tokens(text: str) -> set[str]:
    """把文本切成归一化 token 集合，去掉停用词。"""
    raw = TOKEN_RE.findall((text or "").lower())
    return {t for t in raw if t not in STOPWORDS and len(t) > 0}


@dataclass
class Belief:
    """一条被准入的信念。"""

    id: str
    scope: str
    content: str
    source: str
    confidence: float
    tags: list[str] = field(default_factory=list)
    score: float = 0.0
    admitted_at: float = 0.0

    def to_line(self) -> str:
        return f"[{self.id[:8]}] {self.content} (来源={self.source}, 置信={self.confidence:.2f}, 评分={self.score:.2f})"


@dataclass
class Decision:
    """judge 对一条候选记忆的裁决。"""

    candidate_id: str
    scope: str
    verdict: str  # admit / decline
    score: float
    reason: str
    conflicts: list[str] = field(default_factory=list)
    decided_at: float = 0.0

    @property
    def admitted(self) -> bool:
        return self.verdict == "admit"


@dataclass
class Scope:
    """一个记忆域：用途声明 + 准入阈值。"""

    name: str
    purpose: str
    threshold: float = 0.45
    purpose_tokens: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        if not self.purpose_tokens:
            self.purpose_tokens = tokens(self.purpose)


class PurposeScorer:
    """用途相关性评分：候选内容与域用途的 token 重合度。"""

    @staticmethod
    def relevance(scope: Scope, content: str) -> float:
        ct = tokens(content)
        if not ct or not scope.purpose_tokens:
            return 0.0
        overlap = ct & scope.purpose_tokens
        return len(overlap) / len(ct | scope.purpose_tokens)

    @staticmethod
    def source_trust(source: str) -> float:
        return SOURCE_TRUST.get(source.lower(), 0.2)


class ConflictDetector:
    """冲突检测：token 高度重合但极性相反 -> 判定为矛盾。"""

    def __init__(self) -> None:
        self._pol_cache: dict[str, tuple[bool, bool]] = {}

    def polarity(self, text: str) -> tuple[bool, bool]:
        if text not in self._pol_cache:
            low = text.lower()
            neg = any(w in low for w in NEGATORS)
            aff = any(w in low for w in AFFIRMERS)
            self._pol_cache[text] = (neg, aff)
        return self._pol_cache[text]

    def detect(self, content: str, existing: Iterable[Belief]) -> list[str]:
        ct = tokens(content)
        neg, _ = self.polarity(content)
        hits: list[str] = []
        for b in existing:
            bt = tokens(b.content)
            if not ct or not bt:
                continue
            # 中文单字切分后并集偏大，用较小集合做分母衡量"内容重合度"
            overlap = len(ct & bt) / max(1, min(len(ct), len(bt)))
            bneg, _ = self.polarity(b.content)
            # 内容高度重合且否定语气相反 -> 候选在推翻既有信念
            if overlap >= 0.42 and neg != bneg:
                hits.append(b.id)
        return hits


@dataclass
class GovernancePolicy:
    """治理策略：约束准入流程的可配置规则。"""

    min_confidence: float = 0.0       # 低于此置信度的候选直接拒绝
    max_beliefs_per_scope: int = 1000  # 单域容量上限
    allow_self_source: bool = True     # 是否允许 agent 自述来源
    require_tags: bool = False         # 是否强制要求标签

    def precheck(self, content: str, source: str, confidence: float,
                 tags: list[str] | None) -> str | None:
        """返回拒绝原因；返回 None 表示通过预审。"""
        if confidence < self.min_confidence:
            return f"置信度 {confidence:.2f} 低于策略下限 {self.min_confidence}"
        if not self.allow_self_source and source.lower() == "self":
            return "策略禁止 self 来源的记忆入库"
        if self.require_tags and not tags:
            return "策略要求候选记忆必须携带标签"
        if not content or not content.strip():
            return "空内容不接受"
        return None


class ScopeJudge:
    """独立 judge：对一个域的候选记忆做准入裁决。"""

    def __init__(self, scope: Scope, detector: ConflictDetector | None = None) -> None:
        self.scope = scope
        self.detector = detector or ConflictDetector()

    def evaluate(self, content: str, source: str, confidence: float,
                 existing: list[Belief]) -> tuple[float, str, list[str]]:
        rel = PurposeScorer.relevance(self.scope, content)
        trust = PurposeScorer.source_trust(source)
        # 综合分：用途相关性权重最高，其次来源、置信度
        score = 0.55 * rel + 0.25 * trust + 0.20 * max(0.0, min(1.0, confidence))
        conflicts = self.detector.detect(content, existing)
        if conflicts:
            score -= 0.30 * len(conflicts)
        score = round(max(0.0, min(1.0, score)), 4)
        if score >= self.scope.threshold and not conflicts:
            reason = f"用途相关={rel:.2f} 来源可信={trust:.2f} -> 达到阈值 {self.scope.threshold}"
        elif conflicts:
            reason = f"与 {len(conflicts)} 条既有信念冲突，拒绝入库"
        else:
            reason = f"综合评分 {score:.2f} 低于阈值 {self.scope.threshold}"
        return score, reason, conflicts


class GovernedMemory:
    """顶层治理记忆库：管理多域、准入、拒绝留存与审计。"""

    def __init__(self, policy: GovernancePolicy | None = None) -> None:
        self.scopes: dict[str, Scope] = {}
        self.beliefs: dict[str, list[Belief]] = {}
        self.declined: list[Decision] = []
        self.audit: list[Decision] = []
        self.detector = ConflictDetector()
        self.policy = policy or GovernancePolicy()

    def register_scope(self, name: str, purpose: str, threshold: float = 0.45) -> Scope:
        scope = Scope(name=name, purpose=purpose, threshold=threshold)
        self.scopes[name] = scope
        self.beliefs.setdefault(name, [])
        return scope

    def submit(self, scope_name: str, content: str, source: str = "tool",
               confidence: float = 0.8, tags: list[str] | None = None) -> Decision:
        if scope_name not in self.scopes:
            raise KeyError(f"未注册的记忆域: {scope_name}")
        # 策略预审：不满足硬性规则时直接拒绝，不进入 judge 评分
        precheck_reason = self.policy.precheck(content, source, confidence, tags)
        if precheck_reason:
            cid = uuid.uuid4().hex
            d = Decision(candidate_id=cid, scope=scope_name, verdict="decline",
                         score=0.0, reason="策略预审拒绝：" + precheck_reason,
                         conflicts=[], decided_at=time.time())
            self.declined.append(d)
            self.audit.append(d)
            return d
        if len(self.beliefs[scope_name]) >= self.policy.max_beliefs_per_scope:
            cid = uuid.uuid4().hex
            d = Decision(candidate_id=cid, scope=scope_name, verdict="decline",
                         score=0.0, reason="记忆域容量已满", conflicts=[],
                         decided_at=time.time())
            self.declined.append(d)
            self.audit.append(d)
            return d
        cid = uuid.uuid4().hex
        judge = ScopeJudge(self.scopes[scope_name], self.detector)
        existing = self.beliefs[scope_name]
        score, reason, conflicts = judge.evaluate(content, source, confidence, existing)
        decision = Decision(
            candidate_id=cid, scope=scope_name,
            verdict="admit" if (score >= self.scopes[scope_name].threshold and not conflicts) else "decline",
            score=score, reason=reason, conflicts=conflicts, decided_at=time.time(),
        )
        if decision.admitted:
            belief = Belief(
                id=cid, scope=scope_name, content=content, source=source,
                confidence=confidence, tags=list(tags or []), score=score,
                admitted_at=time.time(),
            )
            existing.append(belief)
        else:
            self.declined.append(decision)
        self.audit.append(decision)
        return decision

    def query(self, scope_name: str, keyword: str = "") -> list[Belief]:
        """查询某域当前信念；keyword 非空时按 token 过滤。"""
        items = list(self.beliefs.get(scope_name, []))
        if keyword:
            kt = tokens(keyword)
            items = [b for b in items if kt & tokens(b.content)]
        return sorted(items, key=lambda b: (-b.score, -b.confidence))

    def decline_log(self, scope_name: str | None = None) -> list[Decision]:
        if scope_name is None:
            return list(self.declined)
        return [d for d in self.declined if d.scope == scope_name]

    def by_tag(self, tag: str) -> list[Belief]:
        """跨域按标签检索已准入信念。"""
        out: list[Belief] = []
        for items in self.beliefs.values():
            out.extend(b for b in items if tag in b.tags)
        return sorted(out, key=lambda b: -b.score)

    def replay_audit(self, scope_name: str | None = None) -> list[str]:
        """按时间顺序回放审计决策（用于可解释性检查）。"""
        rows = self.audit if scope_name is None else [d for d in self.audit if d.scope == scope_name]
        lines = []
        for i, d in enumerate(rows, 1):
            mark = "准入" if d.admitted else "拒绝"
            lines.append(f"{i:02d}. [{mark}] scope={d.scope} score={d.score:.3f} :: {d.reason}")
        return lines

    def stats(self) -> dict:
        admitted = sum(len(v) for v in self.beliefs.values())
        return {
            "scopes": len(self.scopes),
            "admitted": admitted,
            "declined": len(self.declined),
            "decisions": len(self.audit),
            "admit_rate": round(admitted / len(self.audit), 3) if self.audit else 0.0,
        }

    def export(self) -> str:
        """导出可审计的 JSON 快照。"""
        payload = {
            "scopes": {k: {"purpose": v.purpose, "threshold": v.threshold}
                       for k, v in self.scopes.items()},
            "beliefs": {k: [asdict(b) for b in v] for k, v in self.beliefs.items()},
            "declined": [asdict(d) for d in self.declined],
            "stats": self.stats(),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)


def demo() -> None:
    print("=" * 64)
    print(" memory-admission-gate · 受治理的 Agent 记忆准入演示")
    print("=" * 64)
    mem = GovernedMemory()
    mem.register_scope("preferences", "用户偏好 颜色 前端 主题 语言 喜好", threshold=0.35)
    mem.register_scope("incidents", "系统故障 事故 报警 宕机 回滚 事件", threshold=0.40)

    print("\n[1] 提交候选记忆（judge 门控准入）")
    cases = [
        ("preferences", "用户偏好深色主题和蓝色按钮", "human", 0.9),
        ("preferences", "今天的咖啡机坏了", "self", 0.5),       # 与用途无关 -> 拒绝
        ("incidents", "昨晚数据库宕机并触发报警，已回滚", "tool", 0.95),
        ("incidents", "数据库没有宕机，服务一直正常", "peer", 0.7),  # 与上面冲突 -> 拒绝
        ("preferences", "用户喜欢用中文交流", "human", 0.85),
    ]
    for scope, content, source, conf in cases:
        d = mem.submit(scope, content, source, conf)
        mark = "准入" if d.admitted else "拒绝"
        print(f"  [{mark}] {content}")
        print(f"         评分={d.score:.3f}  理由={d.reason}")

    print("\n[2] 查询 preferences 域当前信念（按评分排序）")
    for b in mem.query("preferences"):
        print("  " + b.to_line())

    print("\n[3] 被拒条目留存（可审计）")
    for d in mem.decline_log():
        print(f"  [拒绝] scope={d.scope} 评分={d.score:.3f} 冲突={len(d.conflicts)}")

    print("\n[4] 统计")
    s = mem.stats()
    print(f"  记忆域={s['scopes']} 准入={s['admitted']} 拒绝={s['declined']} "
          f"决策={s['decisions']} 准入率={s['admit_rate']:.0%}")
    print("\n演示完成。")


def main() -> None:
    ap = argparse.ArgumentParser(description="受治理的 Agent 记忆准入系统")
    ap.add_argument("--demo", action="store_true", help="运行内置演示")
    ap.add_argument("--export", action="store_true", help="导出 JSON 快照")
    args = ap.parse_args()
    if args.demo:
        demo()
    elif args.export:
        print(_build_demo_memory().export())
    else:
        demo()


def _build_demo_memory() -> GovernedMemory:
    mem = GovernedMemory()
    mem.register_scope("preferences", "用户偏好 颜色 主题 语言", threshold=0.35)
    mem.submit("preferences", "用户偏好深色主题", "human", 0.9)
    return mem


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""训练箱保护盒更换后的协议兼容性、模拟执行与罩位调度台。

只用 Python 标准库。核心思路：

* 协议是可录入的小状态图：公开动作带角色/凭证守卫，并产生可观察结果。
* 兼容性不是“按钮同名”，而是在忽略内部整理动作（tau 闭包）后，求旧合同与
  新图之间的弱互模拟关系；权威角色/真凭证合同必须一致，旧可观察结果必须保留。
* 兼容性闸门通过后，值班处 Office 才在模拟中分配训练物、师资和空罩，并在
  课程走到终态时产出回执。

命令示例：

    python3 training_bench.py list-protocols
    python3 training_bench.py compat \
        training_data/protocols/old_first_duty_v1.json \
        training_data/protocols/new_faulty_monitor_any_v2.json
    python3 training_bench.py demo
    python3 training_bench.py run-season --method recertify
"""
from __future__ import annotations

import argparse
import copy
import json
import sqlite3
from itertools import product
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "training_data"
PROTOCOL_DIR = DATA_DIR / "protocols"
SEASON_PATH = DATA_DIR / "season.json"
TEACHER_MAPPING_PATH = DATA_DIR / "correspondence_teacher.json"

ROLE_FIRST_DUTY = "first_duty_officer"
ROLE_MONITOR = "monitor"
CREDENTIAL_REAL = "real"
WILDCARD = "*"


class BenchError(RuntimeError):
    """工作台可预期错误。"""


class ProtocolError(BenchError):
    """状态图录入或执行错误。"""


class ResourceError(BenchError):
    """训练物、师资或空罩资源不可用。"""


# ---------------------------------------------------------------------------
# JSON 与协议图
# ---------------------------------------------------------------------------


def load_json(path: str | Path) -> dict[str, Any]:
    with Path(path).open(encoding="utf-8") as fh:
        return json.load(fh)


def resolve_path(name_or_path: str | Path) -> Path:
    p = Path(name_or_path)
    candidates = [p, ROOT / p, DATA_DIR / p, PROTOCOL_DIR / p]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise BenchError(f"文件不存在: {name_or_path}")


def load_protocol(name_or_path: str | Path) -> "Protocol":
    """按路径、协议 id 或 protocols 目录下的文件名加载状态图。"""
    raw = str(name_or_path)
    p = Path(raw)
    candidates: list[Path] = []
    if p.suffix == ".json":
        candidates.extend([p, ROOT / p])
    candidates.extend([
        PROTOCOL_DIR / f"{raw}.json",
        PROTOCOL_DIR / raw,
        DATA_DIR / f"{raw}.json",
        ROOT / raw,
    ])
    for candidate in candidates:
        if candidate.exists() and candidate.is_file():
            data = load_json(candidate)
            return Protocol(data, source=str(candidate))
    raise BenchError(f"找不到协议图: {name_or_path}")


def read_ledger(db_path: str | Path = ROOT / "workshop.db") -> dict[str, Any]:
    """读取 device_care.py 的型号/维修读数台账，并核对协议图引用的型号。"""
    path = Path(db_path)
    if not path.exists():
        return {
            "db": str(path),
            "exists": False,
            "assets": [],
            "protocol_model_checks": [
                {"protocol_id": protocol_id, "model": load_protocol(protocol_id).data.get("model"), "registered": False}
                for protocol_id in [
                    "old_first_duty_v1",
                    "new_correct_merged_v2",
                    "new_faulty_monitor_any_v2",
                    "adapter_old_language_v1",
                    "new_recertified_tight_v2",
                    "teacher_alt_course_v3",
                ]
            ],
        }

    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        assets: list[dict[str, Any]] = []
        for asset_row in connection.execute("SELECT * FROM asset ORDER BY label"):
            asset = dict(asset_row)
            observations = [
                dict(row)
                for row in connection.execute(
                    "SELECT idx, observed_at, measure, reading FROM observation WHERE label=? ORDER BY idx",
                    (asset["label"],),
                )
            ]
            asset["observations"] = observations
            assets.append(asset)
    finally:
        connection.close()

    registered_codes = {item["model"] for item in assets} | {item["label"] for item in assets}
    protocol_checks = []
    for protocol_id in [
        "old_first_duty_v1",
        "new_correct_merged_v2",
        "new_faulty_monitor_any_v2",
        "adapter_old_language_v1",
        "new_recertified_tight_v2",
        "teacher_alt_course_v3",
    ]:
        protocol = load_protocol(protocol_id)
        model = protocol.data.get("model")
        protocol_checks.append({
            "protocol_id": protocol_id,
            "model": model,
            "registered": model in registered_codes,
        })
    return {"db": str(path), "exists": True, "assets": assets, "protocol_model_checks": protocol_checks}


class Protocol:
    """一张小型公开动作状态图。"""

    def __init__(self, data: dict[str, Any], source: str | None = None):
        if not isinstance(data, dict):
            raise ProtocolError("协议必须是 JSON 对象")
        self.data = data
        self.source = source
        self.id = data.get("id")
        if not self.id:
            raise ProtocolError("协议缺少 id")
        self.initial = data.get("initial")
        self.states: dict[str, dict[str, Any]] = data.get("states") or {}
        if not self.initial or self.initial not in self.states:
            raise ProtocolError(f"协议 {self.id} 的 initial 不在 states 中")

        self.transitions: list[dict[str, Any]] = []
        outgoing: dict[str, list[dict[str, Any]]] = {s: [] for s in self.states}
        for index, raw_t in enumerate(data.get("transitions") or []):
            t = dict(raw_t)
            t.setdefault("id", f"{self.id}-transition-{index}")
            t.setdefault("kind", "public")
            t.setdefault("emits", [])
            t.setdefault("actor_roles", [])
            t.setdefault("credentials", [])
            if t.get("from") not in self.states or t.get("to") not in self.states:
                raise ProtocolError(f"协议 {self.id} 的迁移 {t.get('id')} 引用了未知状态")
            if t.get("kind") not in {"public", "internal"}:
                raise ProtocolError(f"迁移 {t['id']} 的 kind 只能是 public/internal")
            if not t.get("action"):
                raise ProtocolError(f"迁移 {t['id']} 缺少 action")
            self.transitions.append(t)
            outgoing[t["from"]].append(t)
        self._outgoing = outgoing

    def outgoing(self, state: str) -> list[dict[str, Any]]:
        return self._outgoing.get(state, [])

    def is_terminal(self, state: str) -> bool:
        return bool(self.states.get(state, {}).get("terminal"))

    def tau_closure(self, state: str) -> set[str]:
        """沿 internal 整理动作可达的状态；内部动作不产生客户可见安全权利。"""
        if state not in self.states:
            raise ProtocolError(f"未知状态: {state}")
        seen = {state}
        stack = [state]
        while stack:
            current = stack.pop()
            for t in self.outgoing(current):
                if t["kind"] == "internal" and t["to"] not in seen:
                    seen.add(t["to"])
                    stack.append(t["to"])
        return seen

    def public_weak_moves(self, state: str) -> list[dict[str, Any]]:
        """从 state 经任意内部整理后可执行的公开迁移（按 id 去重）。"""
        moves: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for reachable in sorted(self.tau_closure(state)):
            for t in self.outgoing(reachable):
                if t["kind"] == "public" and t["id"] not in seen_ids:
                    seen_ids.add(t["id"])
                    moves.append(t)
        return moves

    def resource_requirements(self) -> dict[str, Any]:
        return self.data.get("resource_requirements") or {}


class Correspondence:
    """旧动作语言到另一张图的动作、角色、凭证和观察结果对应。"""

    def __init__(
        self,
        action_map: dict[str, str] | None = None,
        role_map: dict[str, str] | None = None,
        credential_map: dict[str, str] | None = None,
        observable_map: dict[str, str] | None = None,
        name: str = "identity",
    ):
        self.action_map = action_map or {}
        self.role_map = role_map or {}
        self.credential_map = credential_map or {}
        self.observable_map = observable_map or {}
        self.name = name

    @classmethod
    def identity(cls) -> "Correspondence":
        return cls(name="identity")

    @classmethod
    def load(cls, path: str | Path) -> "Correspondence":
        data = load_json(resolve_path(path))
        return cls(
            data.get("action_map", {}),
            data.get("role_map", {}),
            data.get("credential_map", {}),
            data.get("observable_map", {}),
            data.get("name", str(path)),
        )

    def map_action(self, value: str) -> str:
        return self.action_map.get(value, value)

    def map_role(self, value: str) -> str:
        return self.role_map.get(value, value)

    def map_credential(self, value: str) -> str:
        return self.credential_map.get(value, value)

    def map_observable(self, value: str) -> str:
        return self.observable_map.get(value, value)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "action_map": self.action_map,
            "role_map": self.role_map,
            "credential_map": self.credential_map,
            "observable_map": self.observable_map,
        }


# ---------------------------------------------------------------------------
# 守卫、单步模拟与兼容性
# ---------------------------------------------------------------------------


def constraint_values(values: Any) -> tuple[str, ...]:
    if values is None:
        return (WILDCARD,)
    if isinstance(values, str):
        return (values,)
    result = tuple(str(v) for v in values)
    return result or (WILDCARD,)


def guard_accepts(transition: dict[str, Any], event: dict[str, Any]) -> bool:
    """判断一个具体公开事件是否被迁移守卫接受。"""
    allowed_roles = constraint_values(transition.get("actor_roles"))
    allowed_credentials = constraint_values(transition.get("credentials"))
    event_role = event.get("actor_role") or WILDCARD
    event_credential = event.get("credential") or WILDCARD

    if WILDCARD not in allowed_roles and event_role not in allowed_roles:
        return False
    if WILDCARD not in allowed_credentials and event_credential not in allowed_credentials:
        return False
    return True


def contract_security_signature(
    transition: dict[str, Any], mapping: Correspondence
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """动作 + 身份合同 + 真凭证合同。这是安全合同的核心，不能只比按钮名。"""
    action = mapping.map_action(str(transition.get("action", "")))
    roles = tuple(sorted(mapping.map_role(role) for role in constraint_values(transition.get("actor_roles"))))
    credentials = tuple(
        sorted(mapping.map_credential(cred) for cred in constraint_values(transition.get("credentials")))
    )
    return action, roles, credentials


def observable_set(transition: dict[str, Any], mapping: Correspondence) -> set[str]:
    return {mapping.map_observable(str(item)) for item in transition.get("emits", [])}


def contracts_match(
    old_transition: dict[str, Any],
    new_transition: dict[str, Any],
    mapping: Correspondence,
) -> bool:
    """旧安全合同必须在新图上同口径保留；新图可增加适配观察，但不能放宽权威守卫。"""
    if contract_security_signature(old_transition, mapping) != contract_security_signature(
        new_transition, Correspondence.identity()
    ):
        return False
    old_observables = observable_set(old_transition, mapping)
    new_observables = {str(item) for item in new_transition.get("emits", [])}
    return old_observables.issubset(new_observables)


def summarize_step(step: dict[str, Any]) -> dict[str, Any]:
    keep = [
        "accepted",
        "state_before",
        "state_after",
        "transition_id",
        "from_tau_state",
        "emits",
        "reason",
        "candidates",
    ]
    return {key: copy.deepcopy(step[key]) for key in keep if key in step}


def translate_event(event: dict[str, Any], mapping: Correspondence) -> dict[str, Any]:
    translated = copy.deepcopy(event)
    if "action" in translated:
        translated["action"] = mapping.map_action(translated["action"])
    if translated.get("actor_role"):
        translated["actor_role"] = mapping.map_role(translated["actor_role"])
    if translated.get("credential"):
        translated["credential"] = mapping.map_credential(translated["credential"])
    return translated


def load_event_script(value: str) -> list[dict[str, Any]]:
    if value.startswith("@"):
        events = load_json(resolve_path(value[1:]))
    else:
        events = json.loads(value)
    if not isinstance(events, list) or not all(isinstance(event, dict) for event in events):
        raise BenchError("事件脚本必须是 JSON 对象数组")
    return events


def replay_event_script(
    protocol: Protocol,
    state: str | None,
    events: list[dict[str, Any]],
    mapping: Correspondence | None = None,
) -> dict[str, Any]:
    """在一张图上回放老师提供的事件脚本，用于换机模拟。"""
    current_state = state or protocol.initial
    initial_state = current_state
    trace: list[dict[str, Any]] = []
    all_accepted = True
    for event in events:
        effective_event = translate_event(event, mapping) if mapping else copy.deepcopy(event)
        result = step_protocol(protocol, current_state, effective_event)
        trace.append({
            "event": copy.deepcopy(event),
            "effective_event": effective_event,
            "step": summarize_step(result),
        })
        if not result["accepted"]:
            all_accepted = False
            break
        current_state = result["state_after"]
    return {
        "protocol_id": protocol.id,
        "initial_state": initial_state,
        "final_state": current_state,
        "all_events_accepted": all_accepted,
        "trace": trace,
    }


def step_protocol(protocol: Protocol, state: str, event: dict[str, Any]) -> dict[str, Any]:
    """在一张图上执行一个具体公开事件；内部整理可先发生。"""
    if state not in protocol.states:
        raise ProtocolError(f"状态 {state} 不属于协议 {protocol.id}")
    action = event.get("action")
    candidates: list[dict[str, Any]] = []
    for reachable_state in sorted(protocol.tau_closure(state)):
        for transition in protocol.outgoing(reachable_state):
            if transition["kind"] != "public" or transition.get("action") != action:
                continue
            candidate_info = {
                "transition_id": transition["id"],
                "from_tau_state": reachable_state,
                "actor_roles": transition.get("actor_roles", []),
                "credentials": transition.get("credentials", []),
                "emits": transition.get("emits", []),
            }
            if guard_accepts(transition, event):
                return {
                    "accepted": True,
                    "state_before": state,
                    "state_after": transition["to"],
                    "transition_id": transition["id"],
                    "from_tau_state": reachable_state,
                    "transition": copy.deepcopy(transition),
                    "emits": list(transition.get("emits", [])),
                    "reason": None,
                }
            candidates.append(candidate_info)
    return {
        "accepted": False,
        "state_before": state,
        "state_after": None,
        "transition_id": None,
        "emits": [],
        "reason": "no_guard_matching_public_transition",
        "candidates": candidates,
    }


def _move_summary(transition: dict[str, Any], mapping: Correspondence) -> dict[str, Any]:
    return {
        "id": transition["id"],
        "action": transition.get("action"),
        "mapped_action": mapping.map_action(transition.get("action", "")),
        "actor_roles": transition.get("actor_roles", []),
        "credentials": transition.get("credentials", []),
        "emits": transition.get("emits", []),
        "security_signature": list(contract_security_signature(transition, mapping)),
    }


def evaluate_pair(
    old: Protocol,
    new: Protocol,
    old_state: str,
    new_state: str,
    related: set[tuple[str, str]],
    mapping: Correspondence,
) -> list[dict[str, Any]]:
    """检查一对候选状态是否满足双向弱模拟条件。"""
    reasons: list[dict[str, Any]] = []

    for old_t in old.public_weak_moves(old_state):
        matches = [
            new_t
            for new_t in new.public_weak_moves(new_state)
            if contracts_match(old_t, new_t, mapping)
            and (old_t["to"], new_t["to"]) in related
        ]
        if not matches:
            same_action = [
                _move_summary(new_t, Correspondence.identity())
                for new_t in new.public_weak_moves(new_state)
                if mapping.map_action(old_t["action"]) == new_t["action"]
            ]
            reasons.append({
                "direction": "old_public_move_cannot_be_matched",
                "old_state": old_state,
                "new_state": new_state,
                "old_transition": _move_summary(old_t, mapping),
                "new_same_action_candidates": same_action,
                "reason": "新图没有同动作、同身份/凭证合同且后继仍相关的公开迁移。",
            })

    for new_t in new.public_weak_moves(new_state):
        matches = [
            old_t
            for old_t in old.public_weak_moves(old_state)
            if contracts_match(old_t, new_t, mapping)
            and (old_t["to"], new_t["to"]) in related
        ]
        if not matches:
            same_action = [
                _move_summary(old_t, mapping)
                for old_t in old.public_weak_moves(old_state)
                if mapping.map_action(old_t["action"]) == new_t["action"]
            ]
            reasons.append({
                "direction": "new_public_move_not_allowed_by_old_contract",
                "old_state": old_state,
                "new_state": new_state,
                "new_transition": _move_summary(new_t, Correspondence.identity()),
                "old_same_action_candidates": same_action,
                "reason": "新图存在旧安全合同不允许的公开动作或权威放宽。",
            })

    return reasons


def monitor_witness_trace(
    old: Protocol,
    new: Protocol,
    mapping: Correspondence | None = None,
) -> dict[str, Any]:
    """构造一条具体的“监控员确认”模拟步骤，而不是只给抽象不兼容结论。"""
    mapping = mapping or Correspondence.identity()
    prefix_events = [
        {
            "step": "发出保护观察",
            "action": "protection_observe",
            "actor_role": "system",
            "credential": "not_applicable",
        },
        {
            "step": "接上训练物",
            "action": "attach_training_object",
            "actor_role": "instructor",
            "actor_id": "TRAINER-02",
            "credential": "not_applicable",
        },
    ]
    witness_event = {
        "step": "监控员身份实际确认",
        "action": "actual_confirm",
        "actor_id": "MON-07",
        "actor_role": ROLE_MONITOR,
        "credential": CREDENTIAL_REAL,
    }

    trace: list[dict[str, Any]] = []
    old_state = old.initial
    new_state = new.initial
    prefix_ok = True

    for event in prefix_events:
        old_step = step_protocol(old, old_state, event)
        new_step = step_protocol(new, new_state, translate_event(event, mapping))
        trace.append({
            "event": copy.deepcopy(event),
            "old": summarize_step(old_step),
            "new": summarize_step(new_step),
        })
        if not old_step["accepted"] or not new_step["accepted"]:
            prefix_ok = False
            break
        old_state = old_step["state_after"]
        new_state = new_step["state_after"]

    if prefix_ok:
        old_witness = step_protocol(old, old_state, witness_event)
        new_witness = step_protocol(new, new_state, translate_event(witness_event, mapping))
        trace.append({
            "event": copy.deepcopy(witness_event),
            "old_state_before": old_state,
            "new_state_before": new_state,
            "old": summarize_step(old_witness),
            "new": summarize_step(new_witness),
        })
        exposes = (
            not old_witness["accepted"]
            and new_witness["accepted"]
            and new_witness.get("transition", {}).get("action") == "actual_confirm"
        )
        conclusion = (
            "EXPOSED: 旧图拒绝监控员确认，新图却接受；按钮同名不能维持同一安全合同。"
            if exposes
            else "该见证步骤未同时表现为旧拒新受。"
        )
    else:
        old_witness = new_witness = None
        exposes = False
        conclusion = "前置公开动作无法在两图上同口径回放。"

    return {
        "witness_event": copy.deepcopy(witness_event),
        "old_mid_state": old_state if prefix_ok else None,
        "new_mid_state": new_state if prefix_ok else None,
        "trace": trace,
        "exposes_incompatibility": exposes,
        "conclusion": conclusion,
    }


def compare_protocols(
    old: Protocol,
    new: Protocol,
    mapping: Correspondence | None = None,
    include_counterexample: bool = True,
) -> dict[str, Any]:
    """计算弱互模拟关系并给出兼容性报告。"""
    mapping = mapping or Correspondence.identity()
    related = set(product(old.states.keys(), new.states.keys()))
    removal_reasons: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for _ in range(max(10, len(old.states) * len(new.states) + 5)):
        kept: set[tuple[str, str]] = set()
        removed_batch: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for pair in sorted(related):
            reasons = evaluate_pair(old, new, pair[0], pair[1], related, mapping)
            if reasons:
                removed_batch[pair] = reasons
            else:
                kept.add(pair)
        if kept == related:
            break
        for pair, reasons in removed_batch.items():
            removal_reasons.setdefault(pair, reasons)
        related = kept
    else:
        raise BenchError("兼容性关系不动点计算未收敛")

    initial_related = (old.initial, new.initial) in related
    root_diagnostics: list[dict[str, Any]] = []
    for pair, reasons in removal_reasons.items():
        for reason in reasons:
            if reason["direction"] in {
                "old_public_move_cannot_be_matched",
                "new_public_move_not_allowed_by_old_contract",
            }:
                root_diagnostics.append({"pair": list(pair), **reason})
    # 报告只保留前 12 条根因，避免小图输出被所有候选对淹没。
    root_diagnostics = root_diagnostics[:12]

    report: dict[str, Any] = {
        "old_protocol": {"id": old.id, "model": old.data.get("model"), "initial": old.initial},
        "new_protocol": {"id": new.id, "model": new.data.get("model"), "initial": new.initial},
        "correspondence": mapping.to_dict(),
        "compatible": initial_related,
        "relation_size": len(related),
        "initial_pair_related": initial_related,
        "relation_pairs": [list(pair) for pair in sorted(related)],
        "root_diagnostics": root_diagnostics,
    }
    if include_counterexample:
        report["counterexample"] = monitor_witness_trace(old, new, mapping)
    return report


def read_readable_confirmation(evidence: Any) -> dict[str, Any] | None:
    """旧中途票只有读回完整、真实且角色正确的确认证据，才能走重新认证流程。"""
    if not isinstance(evidence, dict) or not evidence.get("readable", True):
        return None
    if evidence.get("credential") != CREDENTIAL_REAL:
        return None
    if evidence.get("actor_role") != ROLE_FIRST_DUTY:
        return None
    if not evidence.get("actor_id"):
        return None
    return copy.deepcopy(evidence)


# ---------------------------------------------------------------------------
# 值班处：人员、训练物、罩位和回执
# ---------------------------------------------------------------------------


class Office:
    def __init__(self, data: dict[str, Any]):
        self.data = copy.deepcopy(data)
        self.run_at = data.get("run_at", "2026-12-03T09:30:00+08:00")
        self.staff: dict[str, dict[str, Any]] = {
            item["id"]: copy.deepcopy(item) for item in data.get("staff", [])
        }
        self.hoods: dict[str, dict[str, Any]] = {
            item["id"]: copy.deepcopy(item) for item in data.get("hoods", [])
        }
        self.objects: dict[str, dict[str, Any]] = {
            item["id"]: copy.deepcopy(item) for item in data.get("training_objects", [])
        }
        self.receipts: list[dict[str, Any]] = []
        self.allocations: list[dict[str, Any]] = []
        self.practices: list[dict[str, Any]] = []

    def free_hood_ids(self) -> list[str]:
        return [hid for hid, hood in sorted(self.hoods.items()) if hood.get("status") == "free"]

    def allocate_hood(
        self,
        ticket_id: str,
        reason: str,
        preferred: str | None = None,
    ) -> list[str]:
        if preferred is not None:
            if preferred not in self.hoods:
                raise ResourceError(f"指定罩 {preferred} 不在值班处台账中")
            candidates = [self.hoods[preferred]]
        else:
            candidates = [hood for hid, hood in sorted(self.hoods.items()) if hood.get("status") == "free"]
        for hood in candidates:
            if hood.get("status") != "free":
                raise ResourceError(f"罩 {hood['id']} 已被占用，不能凭旧报告续开")
            hood["status"] = "occupied"
            hood["ticket_id"] = ticket_id
            hood.pop("occupied_by", None)
            record = {
                "hood_id": hood["id"],
                "ticket_id": ticket_id,
                "reason": reason,
                "allocated_at": self.run_at,
            }
            self.allocations.append(record)
            return [hood["id"]]
        raise ResourceError("没有同时可占用的空罩")

    def release_hood(self, hood_id: str, ticket_id: str | None = None) -> None:
        hood = self.hoods.get(hood_id)
        if hood is None:
            return
        if ticket_id is not None and hood.get("ticket_id") not in {ticket_id, None}:
            # 不释放属于其他票的罩。
            return
        hood["status"] = "free"
        hood["ticket_id"] = None
        hood.pop("occupied_by", None)

    def occupy_practice(self, practice_id: str, hood_ids: list[str], title: str = "") -> None:
        for hood_id in hood_ids:
            hood = self.hoods.get(hood_id)
            if hood is None:
                raise ResourceError(f"已签练习引用未知罩 {hood_id}")
            if hood.get("status") != "free":
                raise ResourceError(f"罩 {hood_id} 已被占用，无法再登记已签练习")
            hood["status"] = "occupied"
            hood["occupied_by"] = practice_id
            hood["ticket_id"] = None
        self.practices.append({"practice_id": practice_id, "title": title, "hood_ids": hood_ids})

    def issue_receipt(self, receipt: dict[str, Any]) -> dict[str, Any]:
        issued = copy.deepcopy(receipt)
        issued.setdefault("receipt_id", f"RCPT-{len(self.receipts) + 1:04d}")
        issued.setdefault("issued_at", self.run_at)
        self.receipts.append(issued)
        return issued

    def snapshot(self) -> dict[str, Any]:
        return {
            "run_at": self.run_at,
            "hoods": copy.deepcopy(list(self.hoods.values())),
            "training_objects": copy.deepcopy(list(self.objects.values())),
            "allocations": copy.deepcopy(self.allocations),
            "practices": copy.deepcopy(self.practices),
            "receipt_count": len(self.receipts),
            "receipt_ids": [r["receipt_id"] for r in self.receipts],
        }


def course_events(
    confirmation_actor_id: str,
    instructor_id: str,
    object_id: str,
    confirmation_role: str = ROLE_FIRST_DUTY,
    confirmation_credential: str = CREDENTIAL_REAL,
) -> list[dict[str, Any]]:
    """一条完整合法老课/新课程的公开事件脚本。"""
    return [
        {
            "step": "发出保护观察",
            "action": "protection_observe",
            "actor_role": "system",
            "credential": "not_applicable",
        },
        {
            "step": "接上训练物",
            "action": "attach_training_object",
            "actor_role": "instructor",
            "actor_id": instructor_id,
            "credential": "not_applicable",
            "object_id": object_id,
        },
        {
            "step": "实际确认",
            "action": "actual_confirm",
            "actor_role": confirmation_role,
            "actor_id": confirmation_actor_id,
            "credential": confirmation_credential,
            "object_id": object_id,
        },
        {
            "step": "打开下一罩",
            "action": "open_next_hood",
            "actor_role": confirmation_role,
            "actor_id": confirmation_actor_id,
            "credential": confirmation_credential,
        },
        {
            "step": "完成指定训练",
            "action": "complete_training",
            "actor_role": "instructor",
            "actor_id": instructor_id,
            "credential": "not_applicable",
        },
    ]


class TrainingSession:
    """一张票在一台（已验证）协议图上的增量模拟会话。"""

    def __init__(
        self,
        office: Office,
        protocol: Protocol,
        spec: dict[str, Any],
        auto_release: bool = True,
    ):
        self.office = office
        self.protocol = protocol
        self.spec = spec
        self.ticket_id = spec["ticket_id"]
        self.state = spec.get("start_state", protocol.initial)
        self.steps: list[dict[str, Any]] = []
        self.allocated_hoods: list[str] = []
        self.external_hood_ids: list[str] = list(spec.get("external_hood_ids", []))
        self.confirmation: dict[str, Any] | None = copy.deepcopy(spec.get("prior_confirmation"))
        self.status = "running"
        self.blocked: dict[str, Any] | None = None
        self.receipt: dict[str, Any] | None = None
        self.auto_release = auto_release
        self.released = False

    def _check_prerequisites(self, event: dict[str, Any]) -> dict[str, Any]:
        actor_id = event.get("actor_id")
        if actor_id:
            staff = self.office.staff.get(actor_id)
            if staff is None:
                return {"ok": False, "reason": "unknown_staff", "actor_id": actor_id}
            if not staff.get("available", True):
                return {"ok": False, "reason": "staff_unavailable", "actor_id": actor_id}
            role = event.get("actor_role")
            if role and role != WILDCARD and role not in staff.get("roles", []):
                return {
                    "ok": False,
                    "reason": "staff_role_mismatch",
                    "actor_id": actor_id,
                    "required_role": role,
                    "staff_roles": staff.get("roles", []),
                }
        object_id = event.get("object_id")
        if object_id:
            obj = self.office.objects.get(object_id)
            if obj is None:
                return {"ok": False, "reason": "unknown_training_object", "object_id": object_id}
            obj["inserted"] = True
            obj["ticket_id"] = self.ticket_id
        return {"ok": True}

    def _block(self, status: str, record: dict[str, Any], reason: str, detail: Any = None) -> dict[str, Any]:
        self.status = status
        self.blocked = {"reason": reason, "detail": detail, "step": record.get("step")}
        self.steps.append(record)
        return record

    def send(self, event: dict[str, Any], step_name: str | None = None) -> dict[str, Any]:
        if self.status in {"completed", "blocked_protocol", "waiting_hood", "stopped_at_intake_reschedule"}:
            raise BenchError(f"会话 {self.ticket_id} 已处于终态 {self.status}，不能继续发送事件")

        record: dict[str, Any] = {
            "step": step_name or event.get("step") or event.get("action"),
            "event": copy.deepcopy(event),
        }
        prerequisite = self._check_prerequisites(event)
        record["prerequisite"] = prerequisite
        if not prerequisite["ok"]:
            return self._block("blocked_prerequisite", record, prerequisite["reason"], prerequisite)

        probe = step_protocol(self.protocol, self.state, event)
        record["protocol_step"] = summarize_step(probe)
        if not probe["accepted"]:
            return self._block(
                "blocked_protocol",
                record,
                "protocol_guard_rejected",
                probe.get("candidates"),
            )

        transition = probe["transition"]
        if transition.get("needs_hoods"):
            preferred = event.get("hood_id") or self.spec.get("hood_id")
            try:
                hood_ids = self.office.allocate_hood(
                    self.ticket_id, f"open:{transition['action']}", preferred=preferred
                )
            except ResourceError as exc:
                record["resource_error"] = str(exc)
                return self._block("waiting_hood", record, "no_available_hood", str(exc))
            self.allocated_hoods.extend(hood_ids)
            record["allocated_hoods"] = hood_ids

        self.state = probe["state_after"]
        record["state_after"] = self.state

        if event.get("action") == "actual_confirm" and event.get("credential") == CREDENTIAL_REAL:
            self.confirmation = {
                "actor_id": event.get("actor_id"),
                "actor_role": event.get("actor_role"),
                "credential": CREDENTIAL_REAL,
                "transition_id": transition["id"],
                "emits": list(transition.get("emits", [])),
                "verified": event.get("actor_role") == ROLE_FIRST_DUTY,
            }

        self.steps.append(record)
        if self.protocol.is_terminal(self.state):
            self.complete()
        return record

    def complete(self) -> dict[str, Any]:
        if self.receipt is not None:
            return self.receipt
        observables = sorted({
            emitted
            for step in self.steps
            for emitted in step.get("protocol_step", {}).get("emits", [])
        })
        receipt_payload = {
            "ticket_id": self.ticket_id,
            "applicant_id": self.spec.get("applicant_id"),
            "order_id": self.spec.get("order_id"),
            "course_id": self.spec.get("course_id"),
            "protocol_id": self.protocol.id,
            "compatibility_verified": bool(self.spec.get("compatibility_verified", True)),
            "confirmation": copy.deepcopy(self.confirmation),
            "hood_ids": list(dict.fromkeys(self.allocated_hoods + self.external_hood_ids)),
            "observables": observables,
            "completed_step_count": len(self.steps),
            "status": "completed",
        }
        self.receipt = self.office.issue_receipt(receipt_payload)
        self.status = "completed"
        if self.auto_release:
            self.release_hoods()
        return self.receipt

    def release_hoods(self) -> None:
        for hood_id in self.allocated_hoods + self.external_hood_ids:
            self.office.release_hood(hood_id, self.ticket_id)
        self.released = True

    def summary(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "applicant_id": self.spec.get("applicant_id"),
            "order_id": self.spec.get("order_id"),
            "course_id": self.spec.get("course_id"),
            "protocol_id": self.protocol.id,
            "status": self.status,
            "state": self.state,
            "blocked": self.blocked,
            "hood_ids": list(dict.fromkeys(self.allocated_hoods + self.external_hood_ids)),
            "confirmation": copy.deepcopy(self.confirmation),
            "receipt": copy.deepcopy(self.receipt),
            "steps": [
                {
                    "step": s.get("step"),
                    "action": s.get("event", {}).get("action"),
                    "accepted": s.get("protocol_step", {}).get("accepted") if "protocol_step" in s else None,
                    "state_after": s.get("state_after"),
                    "allocated_hoods": s.get("allocated_hoods", []),
                    "reason": (s.get("protocol_step") or {}).get("reason") or s.get("resource_error"),
                }
                for s in self.steps
            ],
        }


# ---------------------------------------------------------------------------
# 季末冲突场景
# ---------------------------------------------------------------------------


def load_canonical_protocols() -> dict[str, Protocol]:
    ids = [
        "old_first_duty_v1",
        "new_correct_merged_v2",
        "new_faulty_monitor_any_v2",
        "adapter_old_language_v1",
        "new_recertified_tight_v2",
        "teacher_alt_course_v3",
    ]
    return {protocol_id: load_protocol(protocol_id) for protocol_id in ids}


def run_season(
    scenario: dict[str, Any],
    method: str = "recertify",
    protocols: dict[str, Protocol] | None = None,
) -> dict[str, Any]:
    if method not in {"recertify", "adapter"}:
        raise BenchError("method 只能是 recertify 或 adapter")
    protocols = protocols or load_canonical_protocols()
    office = Office(scenario.get("office", scenario))
    checks: list[dict[str, Any]] = []
    timeline: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    # 1) 先用额外罩 H0 完成不争罩、确认可核的正常单。
    normal = scenario["normal_order"]
    normal_protocol = protocols[normal["new_protocol"]]
    normal_spec = {
        "ticket_id": normal["ticket_id"],
        "applicant_id": normal["applicant_id"],
        "order_id": normal["order_id"],
        "course_id": normal["course_id"],
        "hood_id": normal["hood_id"],
        "compatibility_verified": True,
    }
    normal_session = TrainingSession(office, normal_protocol, normal_spec, auto_release=True)
    for event in course_events(normal["confirmation_actor_id"], normal["instructor_id"], normal["object_id"]):
        normal_session.send(event)
    normal_summary = normal_session.summary()
    timeline.append({
        "at": "2026-12-03T09:00+08:00",
        "stage": "complete_contention_free_normal_order",
        "ticket_id": normal["ticket_id"],
        "hood_id": normal["hood_id"],
        "status": normal_summary["status"],
        "receipt_id": (normal_summary["receipt"] or {}).get("receipt_id"),
    })
    check(
        "normal_order_completed_with_first_duty_confirmation",
        normal_summary["status"] == "completed"
        and normal_summary["confirmation"]["actor_role"] == ROLE_FIRST_DUTY
        and normal_summary["confirmation"]["credential"] == CREDENTIAL_REAL,
        normal_summary["receipt"],
    )

    # 2) 正常单释放 H0 后，另一张已签练习用掉 H0。冲突现场只剩 H1/H2。
    other = scenario["other_signed_practice"]
    office.occupy_practice(other["practice_id"], [other["hood_id"]], other["title"])
    timeline.append({
        "at": "2026-12-03T09:20+08:00",
        "stage": "another_signed_practice_consumes_extra_hood",
        "practice_id": other["practice_id"],
        "hood_id": other["hood_id"],
        "status": "occupied",
    })

    conflict = scenario["conflict"]
    inflight = conflict["inflight_order"]
    dual = conflict["dual_signed_order"]
    inflight_hood_demand = 1 if method == "recertify" else 2
    conflict_snapshot = {
        "run_at": scenario["run_at"],
        "free_hood_ids": office.free_hood_ids(),
        "occupied_hoods": [
            {"hood_id": h["id"], "status": h["status"], "occupied_by": h.get("occupied_by"), "ticket_id": h.get("ticket_id")}
            for h in office.hoods.values()
        ],
        "demand": {
            "dual_signed_order_hoods": dual["requires_hoods"],
            "inflight_order_hoods_under_selected_method": inflight_hood_demand,
        },
        "inflight_before_scheduling": {
            "order_id": inflight["order_id"],
            "ticket_id": inflight["ticket_id"],
            "current_old_state": inflight["current_old_state"],
            "completed_steps": inflight["completed_steps"],
            "remaining_steps": inflight["remaining_steps"],
            "confirmation_readable": bool(read_readable_confirmation(inflight.get("confirmation_evidence"))),
        },
        "dual_before_scheduling": {
            "order_id": dual["order_id"],
            "signed": dual["signed"],
            "tracks": [
                {"track_id": track["track_id"], "training_code": track["training_code"], "hood_id": track["hood_id"], "status": "pending"}
                for track in dual["tracks"]
            ],
        },
        "resolution_policy": "先执行必须同时占两罩的已签双轨单并在两轨完成后释放；再用所选方法续走在途老单。罩可复用，因此按时间顺序办理冲突。",
    }
    schedule: list[dict[str, Any]] = []

    # 3) 办理双罩已签单：两条独立训练轨分别占 H1/H2，各自独立确认和出回执。
    dual_protocol = protocols[dual["new_protocol"]]
    dual_track_summaries: list[dict[str, Any]] = []
    for track in dual["tracks"]:
        track_spec = {
            "ticket_id": track["ticket_id"],
            "applicant_id": dual["applicant_id"],
            "order_id": dual["order_id"],
            "course_id": f"{dual['course_id']}:{track['track_id']}",
            "hood_id": track["hood_id"],
            "compatibility_verified": True,
        }
        session = TrainingSession(office, dual_protocol, track_spec, auto_release=False)
        events = course_events(track["confirmation_actor_id"], track["instructor_id"], track["object_id"])
        for event in events:
            session.send(event)
        summary = session.summary()
        dual_track_summaries.append(summary)
        schedule.append({
            "at": "2026-12-03T09:35+08:00",
            "job": f"DUAL:{track['track_id']}",
            "training_code": track["training_code"],
            "hood_id": track["hood_id"],
            "confirmation_actor_id": track["confirmation_actor_id"],
            "status": summary["status"],
            "receipt_id": (summary["receipt"] or {}).get("receipt_id"),
        })
        check(
            f"dual_track_{track['track_id']}_completed_independently",
            summary["status"] == "completed"
            and summary["hood_ids"] == [track["hood_id"]]
            and summary["confirmation"]["actor_id"] == track["confirmation_actor_id"],
            summary["receipt"],
        )

    for track in dual["tracks"]:
        office.release_hood(track["hood_id"], track["ticket_id"])
    schedule.append({
        "at": "2026-12-03T10:10+08:00",
        "job": "RELEASE_DUAL_HOODS",
        "hood_ids": [track["hood_id"] for track in dual["tracks"]],
        "status": "released_for_next_order",
    })

    # 4) 用所选方法续走在途老票。
    inflight_summary: dict[str, Any] | None = None
    inflight_outcome: dict[str, Any] = {}
    evidence = inflight.get("confirmation_evidence") or {}
    readable_evidence = read_readable_confirmation(evidence)
    old_protocol = protocols[inflight["old_protocol"]]

    if method == "recertify":
        target_protocol = protocols[inflight["new_protocol"]]
        compatibility = compare_protocols(old_protocol, target_protocol, include_counterexample=False)
        mapped_state_pair = (inflight["current_old_state"], "r_duty_confirmed")
        check("inflight_recertified_protocol_compatible", compatibility["compatible"], compatibility["compatible"])
        check("inflight_midstate_has_related_new_state", mapped_state_pair in set(map(tuple, compatibility["relation_pairs"])), mapped_state_pair)
        check("inflight_true_confirmation_readable", readable_evidence is not None, evidence)

        if readable_evidence is None:
            inflight_outcome = {
                "status": "stopped_at_intake_reschedule",
                "reason": "old_midstate_cannot_read_back_real_first_duty_confirmation",
                "remaining_steps": inflight["remaining_steps"],
                "hood_ids": [],
            }
            schedule.append({"at": "2026-12-03T10:15+08:00", "job": "INFLIGHT-OLD-42", "status": "stopped_at_intake_reschedule"})
        else:
            session = TrainingSession(
                office,
                target_protocol,
                {
                    "ticket_id": inflight["ticket_id"],
                    "applicant_id": inflight["applicant_id"],
                    "order_id": inflight["order_id"],
                    "course_id": inflight["course_id"],
                    "start_state": "r_duty_confirmed",
                    "prior_confirmation": readable_evidence,
                    "hood_id": "H1",
                    "compatibility_verified": True,
                },
                auto_release=True,
            )
            session.send({
                "step": "读回第一位值班员真确认后打开下一罩",
                "action": "open_next_hood",
                "actor_role": ROLE_FIRST_DUTY,
                "actor_id": readable_evidence["actor_id"],
                "credential": CREDENTIAL_REAL,
            })
            session.send({
                "step": "完成在途老课剩余指定训练",
                "action": "complete_training",
                "actor_role": "instructor",
                "actor_id": "TRAINER-02",
                "credential": "not_applicable",
            })
            inflight_summary = session.summary()
            inflight_outcome = inflight_summary
            schedule.append({
                "at": "2026-12-03T10:15+08:00",
                "job": "INFLIGHT-OLD-42",
                "method": "recertify",
                "hood_id": "H1",
                "status": inflight_summary["status"],
                "receipt_id": (inflight_summary["receipt"] or {}).get("receipt_id"),
            })
            check("inflight_old_order_completed_via_recertification", inflight_summary["status"] == "completed", inflight_summary["receipt"])

    else:  # adapter
        target_protocol = protocols[inflight["adapter_protocol"]]
        compatibility = compare_protocols(old_protocol, target_protocol, include_counterexample=False)
        mapped_state_pair = (inflight["current_old_state"], "a_independent_old_confirmed")
        check("inflight_adapter_protocol_compatible", compatibility["compatible"], compatibility["compatible"])
        check("inflight_adapter_midstate_has_independent_confirmation_layer", mapped_state_pair in set(map(tuple, compatibility["relation_pairs"])), mapped_state_pair)
        check("adapter_reads_old_true_confirmation", readable_evidence is not None, evidence)

        if readable_evidence is None:
            inflight_outcome = {
                "status": "stopped_at_intake_reschedule",
                "reason": "adapter_cannot_verify_old_confirmation",
                "remaining_steps": inflight["remaining_steps"],
                "hood_ids": [],
            }
        else:
            # 适配护步自身占用第二罩 H2；旧课程末层打开主罩 H1。
            office.allocate_hood(inflight["ticket_id"], "adapter_guard_second_hood", preferred="H2")
            session = TrainingSession(
                office,
                target_protocol,
                {
                    "ticket_id": inflight["ticket_id"],
                    "applicant_id": inflight["applicant_id"],
                    "order_id": inflight["order_id"],
                    "course_id": inflight["course_id"] + ":adapter",
                    "start_state": "a_independent_old_confirmed",
                    "prior_confirmation": readable_evidence,
                    "hood_id": "H1",
                    "external_hood_ids": ["H2"],
                    "compatibility_verified": True,
                },
                auto_release=True,
            )
            session.send({
                "step": "在末层独立旧确认下打开主罩",
                "action": "open_next_hood",
                "actor_role": ROLE_FIRST_DUTY,
                "actor_id": readable_evidence["actor_id"],
                "credential": CREDENTIAL_REAL,
            })
            session.send({
                "step": "完成适配接走的老课",
                "action": "complete_training",
                "actor_role": "instructor",
                "actor_id": "TRAINER-02",
                "credential": "not_applicable",
            })
            inflight_summary = session.summary()
            inflight_outcome = inflight_summary
            schedule.append({
                "at": "2026-12-03T10:15+08:00",
                "job": "INFLIGHT-OLD-42",
                "method": "adapter",
                "hood_ids": ["H1", "H2"],
                "status": inflight_summary["status"],
                "receipt_id": (inflight_summary["receipt"] or {}).get("receipt_id"),
            })
            check("inflight_old_order_completed_via_adapter", inflight_summary["status"] == "completed", inflight_summary["receipt"])

    # 5) 逐申请人审计训练与未完成步骤。
    applicants = [
        {
            "applicant_id": normal["applicant_id"],
            "name": normal["applicant_name"],
            "order_id": normal["order_id"],
            "status": normal_summary["status"],
            "trainings": [{
                "course_id": normal["course_id"],
                "method": "direct_recertified_new_protocol",
                "hood_id": normal["hood_id"],
                "confirmation": normal_summary["confirmation"],
                "receipt_id": (normal_summary["receipt"] or {}).get("receipt_id"),
                "completed_steps": [step["step"] for step in normal_summary["steps"] if step.get("accepted")],
                "remaining_steps": [],
            }],
        },
        {
            "applicant_id": inflight["applicant_id"],
            "name": inflight["applicant_name"],
            "order_id": inflight["order_id"],
            "status": inflight_outcome.get("status"),
            "trainings": [{
                "course_id": inflight["course_id"],
                "method": method,
                "hood_ids": inflight_outcome.get("hood_ids") or (inflight_summary or {}).get("hood_ids", []),
                "confirmation": (inflight_summary or {}).get("confirmation") or readable_evidence,
                "receipt_id": ((inflight_summary or {}).get("receipt") or {}).get("receipt_id"),
                "completed_steps": inflight["completed_steps"] + (
                    [step["step"] for step in (inflight_summary or {}).get("steps", []) if step.get("accepted")]
                    if inflight_summary else []
                ),
                "remaining_steps": [] if inflight_outcome.get("status") == "completed" else inflight["remaining_steps"],
            }],
        },
        {
            "applicant_id": dual["applicant_id"],
            "name": dual["applicant_name"],
            "order_id": dual["order_id"],
            "status": "completed" if all(s["status"] == "completed" for s in dual_track_summaries) else "partial",
            "trainings": [
                {
                    "track_id": track["track_id"],
                    "course_id": f"{dual['course_id']}:{track['track_id']}",
                    "training_code": track["training_code"],
                    "training_name": track["training_name"],
                    "hood_id": track["hood_id"],
                    "confirmation_actor_id": track["confirmation_actor_id"],
                    "receipt_id": (summary["receipt"] or {}).get("receipt_id"),
                    "completed_steps": [step["step"] for step in summary["steps"] if step.get("accepted")],
                    "remaining_steps": [],
                }
                for track, summary in zip(dual["tracks"], dual_track_summaries)
            ],
        },
    ]

    return {
        "season_id": scenario.get("season_id"),
        "run_at": scenario.get("run_at"),
        "method_selected": method,
        "selected_by_design": method == "recertify",
        "ok": all(check_item["ok"] for check_item in checks),
        "checks": checks,
        "timeline": timeline,
        "conflict_snapshot": conflict_snapshot,
        "schedule": schedule,
        "applicants": applicants,
        "resource_final": office.snapshot(),
        "receipts": office.receipts,
    }


# ---------------------------------------------------------------------------
# 全量合成演示
# ---------------------------------------------------------------------------


def validation_office(season: dict[str, Any], hoods: list[dict[str, Any]], objects: list[dict[str, Any]]) -> Office:
    source = season.get("office", season)
    return Office({
        "run_at": "2026-12-03T08:00:00+08:00",
        "staff": source["staff"],
        "hoods": hoods,
        "training_objects": objects,
    })


def run_demo(output_path: str | Path | None = None) -> dict[str, Any]:
    season = load_json(SEASON_PATH)
    protocols = load_canonical_protocols()
    teacher_mapping = Correspondence.load(TEACHER_MAPPING_PATH)

    reports = {
        "old_vs_correct_merged": compare_protocols(
            protocols["old_first_duty_v1"], protocols["new_correct_merged_v2"]
        ),
        "old_vs_faulty_monitor_any": compare_protocols(
            protocols["old_first_duty_v1"], protocols["new_faulty_monitor_any_v2"]
        ),
        "old_vs_adapter": compare_protocols(
            protocols["old_first_duty_v1"], protocols["adapter_old_language_v1"]
        ),
        "old_vs_teacher_alt_with_correspondence": compare_protocols(
            protocols["old_first_duty_v1"], protocols["teacher_alt_course_v3"], teacher_mapping
        ),
    }

    validation_cases: list[dict[str, Any]] = []

    # A. 正确新图 + 额外空罩 + 师资：完整老课可接回并出回执。
    happy_office = validation_office(season, [
        {"id": "H-V1", "label": "验证1号罩", "status": "free"},
        {"id": "H-V2", "label": "验证2号罩", "status": "free"},
    ], [{"id": "OBJ-V-1", "label": "验证训练物", "inserted": False, "ticket_id": None}])
    happy_session = TrainingSession(
        happy_office,
        protocols["new_correct_merged_v2"],
        {"ticket_id": "T-VAL-HAPPY", "applicant_id": "A-VAL-HAPPY", "order_id": "O-VAL-HAPPY",
         "course_id": "COURSE-OLD-RECONNECT", "hood_id": "H-V1", "compatibility_verified": True},
    )
    for event in course_events("DUTY-01", "TRAINER-02", "OBJ-V-1"):
        happy_session.send(event)
    happy_summary = happy_session.summary()
    validation_cases.append({
        "case": "happy_path_equivalent_confirmation_extra_hood_staff",
        "expected": "completed",
        "outcome": happy_summary["status"],
        "receipt_id": (happy_summary["receipt"] or {}).get("receipt_id"),
        "confirmation": happy_summary["confirmation"],
        "hood_ids": happy_summary["hood_ids"],
        "steps": happy_summary["steps"],
        "passed": happy_summary["status"] == "completed"
        and happy_summary["confirmation"]["actor_role"] == ROLE_FIRST_DUTY,
    })

    # B. 故障图把监控员放宽为任何人：兼容性闸门拦截；沙盒中可见错误接受。
    faulty_report = reports["old_vs_faulty_monitor_any"]
    faulty_trace = faulty_report["counterexample"]
    sandbox_office = validation_office(season, [
        {"id": "H-F1", "label": "故障沙盒罩", "status": "free"},
    ], [{"id": "OBJ-F1", "label": "故障沙盒训练物", "inserted": False, "ticket_id": None}])
    sandbox_session = TrainingSession(
        sandbox_office,
        protocols["new_faulty_monitor_any_v2"],
        {"ticket_id": "T-VAL-FAULTY-SANDBOX", "applicant_id": "A-VAL-MONITOR",
         "order_id": "O-VAL-FAULTY", "course_id": "COURSE-FAULTY-ROLE-WIDENING",
         "hood_id": "H-F1", "compatibility_verified": False},
    )
    faulty_events = [
        {"step": "发出保护观察", "action": "protection_observe", "actor_role": "system", "credential": "not_applicable"},
        {"step": "接上训练物", "action": "attach_training_object", "actor_role": "instructor",
         "actor_id": "TRAINER-02", "credential": "not_applicable", "object_id": "OBJ-F1"},
        {"step": "监控员确认（错识为任何人）", "action": "actual_confirm", "actor_role": ROLE_MONITOR,
         "actor_id": "MON-07", "credential": CREDENTIAL_REAL, "object_id": "OBJ-F1"},
        {"step": "监控员尝试开罩", "action": "open_next_hood", "actor_role": ROLE_MONITOR,
         "actor_id": "MON-07", "credential": CREDENTIAL_REAL},
        {"step": "完成训练", "action": "complete_training", "actor_role": "instructor",
         "actor_id": "TRAINER-02", "credential": "not_applicable"},
    ]
    for event in faulty_events:
        sandbox_session.send(event)
    sandbox_summary = sandbox_session.summary()
    validation_cases.append({
        "case": "faulty_monitor_confirmation_misrecognized_as_any_identity",
        "expected": "compatibility_gate_blocks_production; concrete witness shows old rejects/new accepts",
        "compatibility": {"compatible": faulty_report["compatible"], "relation_size": faulty_report["relation_size"]},
        "concrete_exposing_simulation_step": faulty_trace,
        "trial_bench_gate": "BLOCKED",
        "production_receipt_issued": False,
        "sandbox_without_gate": {
            "status": sandbox_summary["status"],
            "receipt_id": (sandbox_summary["receipt"] or {}).get("receipt_id"),
            "wrong_confirmation": sandbox_summary["confirmation"],
            "hood_ids": sandbox_summary["hood_ids"],
            "note": "仅用于暴露危险；生产值班处不得对未通过兼容性的图发回执。",
        },
        "passed": (not faulty_report["compatible"])
        and faulty_trace["exposes_incompatibility"]
        and sandbox_summary["status"] == "completed"
        and sandbox_summary["confirmation"]["actor_role"] == ROLE_MONITOR,
    })

    # C. 恢复正确图后，监控员确认在运行时被守卫拒绝。
    monitor_block_office = validation_office(season, [
        {"id": "H-M1", "label": "监控拦截罩", "status": "free"},
    ], [{"id": "OBJ-M1", "label": "监控拦截训练物", "inserted": False, "ticket_id": None}])
    monitor_session = TrainingSession(
        monitor_block_office,
        protocols["new_correct_merged_v2"],
        {"ticket_id": "T-VAL-MONITOR-BLOCKED", "applicant_id": "A-VAL-MONITOR-OK",
         "order_id": "O-VAL-MONITOR-BLOCKED", "course_id": "COURSE-CORRECT-ROLE-GUARD", "hood_id": "H-M1"},
    )
    for event in course_events("DUTY-01", "TRAINER-02", "OBJ-M1")[:2]:
        monitor_session.send(event)
    monitor_session.send({
        "step": "恢复正确流程后仍由监控员确认",
        "action": "actual_confirm",
        "actor_role": ROLE_MONITOR,
        "actor_id": "MON-07",
        "credential": CREDENTIAL_REAL,
        "object_id": "OBJ-M1",
    })
    monitor_block_summary = monitor_session.summary()
    validation_cases.append({
        "case": "restored_correct_graph_blocks_monitor_confirmation_at_runtime",
        "expected": "blocked_protocol",
        "outcome": monitor_block_summary["status"],
        "blocked": monitor_block_summary["blocked"],
        "receipt_id": (monitor_block_summary["receipt"] or {}).get("receipt_id"),
        "passed": monitor_block_summary["status"] == "blocked_protocol"
        and monitor_block_summary["receipt"] is None
        and monitor_block_summary["hood_ids"] == [],
    })

    # D. 确认正确，但开罩前唯一空罩被另一已签练习占用。
    contention_office = validation_office(season, [
        {"id": "H-C1", "label": "冲突验证罩", "status": "free"},
    ], [{"id": "OBJ-C1", "label": "罩位冲突训练物", "inserted": False, "ticket_id": None}])
    contention_session = TrainingSession(
        contention_office,
        protocols["new_recertified_tight_v2"],
        {"ticket_id": "T-VAL-HOOD-CONTENTION", "applicant_id": "A-VAL-HOOD",
         "order_id": "O-VAL-HOOD-CONTENTION", "course_id": "COURSE-CONFIRMED-BUT-NO-HOOD", "hood_id": "H-C1"},
    )
    for event in course_events("DUTY-01", "TRAINER-02", "OBJ-C1")[:3]:
        contention_session.send(event)
    confirmed_before_other = copy.deepcopy(contention_session.confirmation)
    contention_office.occupy_practice("P-OTHER-SIGNED-13", ["H-C1"], "另一已签练习")
    contention_session.send({
        "step": "确认报告有效后申请开罩",
        "action": "open_next_hood",
        "actor_role": ROLE_FIRST_DUTY,
        "actor_id": "DUTY-01",
        "credential": CREDENTIAL_REAL,
    })
    contention_summary = contention_session.summary()
    validation_cases.append({
        "case": "valid_confirmation_cannot_override_hood_already_used_by_signed_practice",
        "expected": "waiting_hood",
        "confirmation_still_verified": confirmed_before_other,
        "outcome": contention_summary["status"],
        "blocked": contention_summary["blocked"],
        "receipt_id": (contention_summary["receipt"] or {}).get("receipt_id"),
        "final_hood_state": contention_office.hoods["H-C1"],
        "passed": contention_summary["status"] == "waiting_hood"
        and contention_summary["receipt"] is None
        and contention_office.hoods["H-C1"]["occupied_by"] == "P-OTHER-SIGNED-13",
    })

    # E. 只有一套罩时，重新认证紧缩流程可完成新课程。
    one_hood_office = validation_office(season, [
        {"id": "H-ONE", "label": "单罩站点唯一罩", "status": "free"},
    ], [{"id": "OBJ-ONE", "label": "单罩课程训练物", "inserted": False, "ticket_id": None}])
    one_hood_session = TrainingSession(
        one_hood_office,
        protocols["new_recertified_tight_v2"],
        {"ticket_id": "T-VAL-ONE-HOOD", "applicant_id": "A-VAL-ONE-HOOD",
         "order_id": "O-VAL-ONE-HOOD", "course_id": "COURSE-RECERTIFIED-ONE-HOOD", "hood_id": "H-ONE"},
    )
    for event in course_events("DUTY-02", "TRAINER-02", "OBJ-ONE"):
        one_hood_session.send(event)
    one_hood_summary = one_hood_session.summary()
    validation_cases.append({
        "case": "recertified_tight_flow_runs_at_one_hood_site",
        "expected": "completed",
        "outcome": one_hood_summary["status"],
        "receipt_id": (one_hood_summary["receipt"] or {}).get("receipt_id"),
        "hood_ids": one_hood_summary["hood_ids"],
        "passed": one_hood_summary["status"] == "completed" and one_hood_summary["hood_ids"] == ["H-ONE"],
    })

    # F. 适配护步需要第二罩；只有一套罩时不能完成该适配老课。
    adapter_one_office = validation_office(season, [
        {"id": "H-ONE", "label": "单罩站点唯一罩", "status": "free"},
    ], [{"id": "OBJ-AD", "label": "适配老课训练物", "inserted": False, "ticket_id": None}])
    adapter_one_office.allocate_hood("T-VAL-ADAPTER-ONE", "adapter_second_protection_hood", preferred="H-ONE")
    adapter_one_session = TrainingSession(
        adapter_one_office,
        protocols["adapter_old_language_v1"],
        {"ticket_id": "T-VAL-ADAPTER-ONE", "applicant_id": "A-VAL-ADAPTER-ONE",
         "order_id": "O-VAL-ADAPTER-ONE", "course_id": "COURSE-ADAPTER-NEEDS-SECOND-HOOD"},
        auto_release=False,
    )
    for event in course_events("DUTY-01", "TRAINER-02", "OBJ-AD"):
        adapter_one_session.send(event)
        if adapter_one_session.status != "running":
            break
    adapter_one_summary = adapter_one_session.summary()
    validation_cases.append({
        "case": "adapter_guard_requires_a_second_hood",
        "expected": "waiting_hood",
        "outcome": adapter_one_summary["status"],
        "blocked": adapter_one_summary["blocked"],
        "passed": adapter_one_summary["status"] == "waiting_hood" and adapter_one_summary["receipt"] is None,
    })

    # G. 旧中途状态读不回真确认：停受理处改约。
    unreadable = {"actor_id": "DUTY-01", "actor_role": ROLE_FIRST_DUTY, "credential": "unknown", "readable": False}
    validation_cases.append({
        "case": "unreadable_midstate_real_confirmation_stops_at_intake",
        "expected": "stopped_at_intake_reschedule",
        "read_back_result": read_readable_confirmation(unreadable),
        "action": "不分配罩、不续走、不出回执，转受理处改约",
        "passed": read_readable_confirmation(unreadable) is None,
    })

    # 季末冲突：默认选择重新认证（只需一罩且证据可读）；同时跑适配备选作对照。
    season_recert = run_season(season, "recertify", protocols)
    season_adapter = run_season(season, "adapter", protocols)

    all_validation_passed = all(case["passed"] for case in validation_cases)
    report = {
        "title": "保护盒更换后的旧操作兼容性与值班处调度报告",
        "generated_scenario_date": season["run_at"],
        "ledger": read_ledger(ROOT / "workshop.db"),
        "compatibility_summary": {
            key: {
                "compatible": value["compatible"],
                "initial_pair_related": value["initial_pair_related"],
                "relation_size": value["relation_size"],
                "counterexample_exposes": value.get("counterexample", {}).get("exposes_incompatibility"),
                "counterexample_conclusion": value.get("counterexample", {}).get("conclusion"),
            }
            for key, value in reports.items()
        },
        "compatibility_reports": reports,
        "validation_cases": validation_cases,
        "selected_method": "recertify",
        "selection_reason": "在途老票保留了可读回的第一位值班员 real 确认；重新认证流程只需 1 罩，可先让双罩已签单占用 H1/H2，完成释放后续走老票，不争罩且确认可核。",
        "season_selected_recertify": season_recert,
        "season_alternative_adapter_comparison": {
            "method": "adapter",
            "ok": season_adapter["ok"],
            "checks": season_adapter["checks"],
            "conflict_snapshot": season_adapter["conflict_snapshot"],
            "schedule": season_adapter["schedule"],
            "applicants": season_adapter["applicants"],
            "resource_final": season_adapter["resource_final"],
            "tradeoff": "适配法可接走不能重录的老课并保留末层独立旧确认，但在该冲突现场需要 H1+H2 两套罩；因此必须等双罩单释放后才能续走。",
        },
        "overall_ok": all_validation_passed and season_recert["ok"] and season_adapter["ok"],
    }

    if output_path is not None:
        out = Path(output_path)
        if not out.is_absolute():
            out = ROOT / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_json(payload: Any, exit_code: int = 0) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    raise SystemExit(exit_code)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="训练箱协议兼容性、模拟与罩位调度台")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-protocols", help="列出可录入/已录入的状态图")

    ledger = sub.add_parser("ledger", help="读取 device_care 台账的型号和维修读数")
    ledger.add_argument("--db", default=str(ROOT / "workshop.db"))

    validate = sub.add_parser("validate-protocol", help="校验一张协议图")
    validate.add_argument("protocol")

    compat = sub.add_parser("compat", help="计算旧图与新图的弱互模拟兼容性")
    compat.add_argument("old_protocol")
    compat.add_argument("new_protocol")
    compat.add_argument("--correspondence", help="动作/角色/观察对应 JSON")
    compat.add_argument("--output", help="把完整 JSON 报告写入文件")
    compat.add_argument("--allow-incompatible", action="store_true", help="不兼容时仍以退出码 0 返回")

    step = sub.add_parser("step", help="在一张图上执行单个 JSON 事件")
    step.add_argument("protocol")
    step.add_argument("--state", required=True)
    step.add_argument("--event", required=True, help="事件 JSON 字符串")
    step.add_argument("--mapping", help="把事件从旧动作语言翻译到该图的对应文件")

    simulate = sub.add_parser("simulate", help="在一张图上回放事件脚本，做换机模拟")
    simulate.add_argument("protocol")
    simulate.add_argument("--state", help="起始状态，默认协议 initial")
    simulate.add_argument("--events", required=True, help="JSON 事件数组，或 @events.json")
    simulate.add_argument("--mapping", help="把事件从旧动作语言翻译到该图的对应文件")

    demo = sub.add_parser("demo", help="运行全部规定验证、反例和季末冲突场景")
    demo.add_argument("--output", default=str(DATA_DIR / "demo_report.json"))

    season = sub.add_parser("run-season", help="运行季末在途老单与双罩已签单冲突")
    season.add_argument("--scenario", default=str(SEASON_PATH))
    season.add_argument("--method", choices=["recertify", "adapter"], default="recertify")
    season.add_argument("--output", default=None)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "list-protocols":
        rows = []
        for path in sorted(PROTOCOL_DIR.glob("*.json")):
            data = load_json(path)
            rows.append({
                "file": path.name,
                "id": data.get("id"),
                "name": data.get("name"),
                "model": data.get("model"),
                "initial": data.get("initial"),
                "state_count": len(data.get("states", {})),
                "transition_count": len(data.get("transitions", [])),
            })
        _print_json({"protocols": rows})

    if args.command == "ledger":
        _print_json(read_ledger(args.db))

    if args.command == "validate-protocol":
        protocol = load_protocol(args.protocol)
        _print_json({"valid": True, "id": protocol.id, "states": len(protocol.states), "transitions": len(protocol.transitions)})

    if args.command == "compat":
        old = load_protocol(args.old_protocol)
        new = load_protocol(args.new_protocol)
        mapping = Correspondence.load(args.correspondence) if args.correspondence else Correspondence.identity()
        report = compare_protocols(old, new, mapping)
        if args.output:
            out = Path(args.output)
            if not out.is_absolute():
                out = ROOT / out
            out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        summary = {
            "compatible": report["compatible"],
            "old": report["old_protocol"],
            "new": report["new_protocol"],
            "relation_size": report["relation_size"],
            "counterexample": report["counterexample"],
            "output": str(args.output) if args.output else None,
        }
        _print_json(summary, 0 if report["compatible"] or args.allow_incompatible else 2)

    if args.command == "step":
        protocol = load_protocol(args.protocol)
        event = json.loads(args.event)
        mapping = Correspondence.load(args.mapping) if args.mapping else None
        if mapping:
            event = translate_event(event, mapping)
        _print_json(step_protocol(protocol, args.state, event))

    if args.command == "simulate":
        protocol = load_protocol(args.protocol)
        events = load_event_script(args.events)
        mapping = Correspondence.load(args.mapping) if args.mapping else None
        result = replay_event_script(protocol, args.state, events, mapping)
        _print_json(result, 0 if result["all_events_accepted"] else 3)

    if args.command == "demo":
        report = run_demo(args.output)
        print(json.dumps({
            "overall_ok": report["overall_ok"],
            "compatibility_summary": report["compatibility_summary"],
            "validation_cases": [
                {"case": c["case"], "passed": c["passed"], "outcome": c.get("outcome", c.get("trial_bench_gate"))}
                for c in report["validation_cases"]
            ],
            "selected_method": report["selected_method"],
            "season_recert_ok": report["season_selected_recertify"]["ok"],
            "season_adapter_ok": report["season_alternative_adapter_comparison"]["ok"],
            "report_written_to": args.output,
        }, ensure_ascii=False, indent=2))
        raise SystemExit(0 if report["overall_ok"] else 1)

    if args.command == "run-season":
        scenario = load_json(args.scenario)
        result = run_season(scenario, args.method)
        output = args.output or str(DATA_DIR / f"season_report_{args.method}.json")
        out = Path(output)
        if not out.is_absolute():
            out = ROOT / out
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        _print_json({
            "ok": result["ok"],
            "method": result["method_selected"],
            "schedule": result["schedule"],
            "applicants": [
                {"applicant_id": a["applicant_id"], "status": a["status"], "trainings": a["trainings"]}
                for a in result["applicants"]
            ],
            "resource_final": result["resource_final"],
            "report_written_to": str(out),
        }, 0 if result["ok"] else 1)


if __name__ == "__main__":
    main()

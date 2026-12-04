"""向量层参数注册表：键、分组、默认/范围/说明与校验。

依赖：仅标准库；不依赖 FastAPI 与存储。
关系：配置页 /api/vector/params* 的唯一元数据源；VectorStore 用它做参数校验。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

GROUP_HIT = "A 命中判据"
GROUP_TRUST = "B 回写与信任"
GROUP_RECHECK = "C 抽样复核率"
GROUP_OBSERVE = "D 观察期与升级"
GROUP_CAPACITY = "E 淘汰与容量"
GROUP_ENGINE = "F 引擎"
GROUP_TASK = "G 任务与滑窗"


@dataclass(frozen=True)
class ParamSpec:
    key: str
    group: str
    label: str
    kind: str  # int | float | bool | str
    description: str
    minimum: float | None = None
    maximum: float | None = None
    step: float = 0.01
    readonly: bool = False
    deprecated: bool = False
    # 当前版本不参与决策（展示/预留），页面标注提示
    advisory: bool = False


def _spec(
    key: str,
    group: str,
    label: str,
    description: str,
    *,
    kind: str = "float",
    minimum: float | None = None,
    maximum: float | None = None,
    step: float = 0.01,
    readonly: bool = False,
    deprecated: bool = False,
    advisory: bool = False,
) -> ParamSpec:
    return ParamSpec(
        key=key,
        group=group,
        label=label,
        kind=kind,
        description=description,
        minimum=minimum,
        maximum=maximum,
        step=step,
        readonly=readonly,
        deprecated=deprecated,
        advisory=advisory,
    )


SPECS: dict[str, ParamSpec] = {
    "vector.sim_th_default": _spec(
        "vector.sim_th_default", GROUP_HIT, "sim_th_default", "默认相似度门槛，低于则降级",
        minimum=0.60, maximum=0.95, step=0.01,
    ),
    "vector.gap_th_default": _spec(
        "vector.gap_th_default", GROUP_HIT, "gap_th_default", "top1 与 top2 的最小差值",
        minimum=0.02, maximum=0.30, step=0.005,
    ),
    "vector.conf_high": _spec(
        "vector.conf_high", GROUP_HIT, "conf_high", "无兜底时可直接信任的 d1router 置信度",
        minimum=0.50, maximum=0.95,
    ),
    "vector.easy_floor": _spec(
        "vector.easy_floor", GROUP_HIT, "easy_floor", "高于该值视为简单样本，权重 1.0",
        minimum=0.50, maximum=0.99,
    ),
    "vector.near_tie_gap": _spec(
        "vector.near_tie_gap", GROUP_HIT, "near_tie_gap", "擦线样本的 top1-top2 上限",
        minimum=0.0, maximum=0.30, step=0.005,
    ),
    "vector.near_tie_top2": _spec(
        "vector.near_tie_top2", GROUP_HIT, "near_tie_top2", "擦线样本的第二候选下限",
        minimum=0.0, maximum=1.0,
    ),
    "vector.sim_th_floor": _spec(
        "vector.sim_th_floor", GROUP_HIT, "sim_th_floor", "自适应阈值下限",
        minimum=0.30, maximum=0.95,
    ),
    "vector.sim_th_ceil": _spec(
        "vector.sim_th_ceil", GROUP_HIT, "sim_th_ceil", "自适应阈值上限",
        minimum=0.60, maximum=1.0,
    ),
    "vector.gap_th_floor": _spec(
        "vector.gap_th_floor", GROUP_HIT, "gap_th_floor", "gap 阈值下限",
        minimum=0.0, maximum=0.30, step=0.005,
    ),
    "vector.gap_th_ceil": _spec(
        "vector.gap_th_ceil", GROUP_HIT, "gap_th_ceil", "gap 阈值上限",
        minimum=0.05, maximum=1.0, step=0.005,
    ),
    "vector.single_hit_margin": _spec(
        "vector.single_hit_margin", GROUP_HIT, "single_hit_margin",
        "仅 1 条候选时在 sim_th 上追加的安全余量（无 gap 兜底）",
        minimum=0.0, maximum=0.30, step=0.01,
    ),
    "vector.query_k": _spec(
        "vector.query_k", GROUP_HIT, "query_k", "检索邻居数", kind="int", minimum=1, maximum=50, step=1,
    ),
    "vector.writeback_enabled": _spec(
        "vector.writeback_enabled", GROUP_TRUST, "writeback_enabled", "是否允许自动回写样本", kind="bool",
    ),
    "vector.promote_test": _spec(
        "vector.promote_test", GROUP_TRUST, "promote_test", "测试租户样本通过质检后是否同步到线上租户", kind="bool",
        advisory=True,
    ),
    "vector.promote_target": _spec(
        "vector.promote_target", GROUP_TRUST, "promote_target", "测试样本提升的目标 task", kind="str",
        advisory=True,
    ),
    "vector.sample_recheck_rate": _spec(
        "vector.sample_recheck_rate", GROUP_TRUST, "sample_recheck_rate", "通用抽样复核率（来源缺失时使用）",
        minimum=0.0, maximum=1.0, readonly=True, advisory=True,
    ),
    "vector.writeback_gap": _spec(
        "vector.writeback_gap", GROUP_TRUST, "writeback_gap", "旧版固定 gap 门槛，已由双门信任链替代",
        minimum=0.0, maximum=1.0, readonly=True, deprecated=True,
    ),
    "vector.fallback_conf": _spec(
        "vector.fallback_conf", GROUP_TRUST, "fallback_conf", "兜底触发的参考置信度（展示用）",
        minimum=0.0, maximum=1.0, readonly=True, advisory=True,
    ),
    "vector.recheck_rate.generative_override": _spec(
        "vector.recheck_rate.generative_override", GROUP_RECHECK, "generative_override",
        "兜底改判样本抽查率；已 protected，默认零抽查", minimum=0.0, maximum=1.0,
    ),
    "vector.recheck_rate.fallback_confirmed": _spec(
        "vector.recheck_rate.fallback_confirmed", GROUP_RECHECK, "fallback_confirmed",
        "兜底一致样本抽查率", minimum=0.0, maximum=1.0,
    ),
    "vector.recheck_rate.d1_high": _spec(
        "vector.recheck_rate.d1_high", GROUP_RECHECK, "d1_high",
        "高置信直判样本抽查率", minimum=0.0, maximum=1.0,
    ),
    "vector.recheck_rate.low_margin": _spec(
        "vector.recheck_rate.low_margin", GROUP_RECHECK, "low_margin",
        "擦线样本抽查率；调高更准但更费 token", minimum=0.0, maximum=1.0,
    ),
    "vector.observe_days": _spec(
        "vector.observe_days", GROUP_OBSERVE, "observe_days", "新样本观察期天数",
        kind="int", minimum=1, maximum=90, step=1,
    ),
    "vector.consistency_floor": _spec(
        "vector.consistency_floor", GROUP_OBSERVE, "consistency_floor", "观察期内最低一致率",
        minimum=0.0, maximum=1.0,
    ),
    "vector.min_hits_for_check": _spec(
        "vector.min_hits_for_check", GROUP_OBSERVE, "min_hits_for_check", "触发观察期质检的最少命中数",
        kind="int", minimum=1, maximum=100, step=1,
    ),
    "vector.promote_confirmations": _spec(
        "vector.promote_confirmations", GROUP_OBSERVE, "promote_confirmations", "自动升级 protected 所需复核一致次数",
        kind="int", minimum=1, maximum=10, step=1,
    ),
    "vector.half_life_days": _spec(
        "vector.half_life_days", GROUP_CAPACITY, "half_life_days", "价值衰减半衰期（天）",
        minimum=1, maximum=90, step=1,
    ),
    "vector.max_samples_per_task": _spec(
        "vector.max_samples_per_task", GROUP_CAPACITY, "max_samples_per_task", "单 task 样本上限",
        kind="int", minimum=100, maximum=200000, step=100,
    ),
    "vector.global_max_samples": _spec(
        "vector.global_max_samples", GROUP_CAPACITY, "max_samples_global", "全库样本上限",
        kind="int", minimum=100, maximum=1000000, step=1000,
    ),
    "vector.easy_quota": _spec(
        "vector.easy_quota", GROUP_CAPACITY, "easy_quota", "简单样本建议配额（展示用）",
        kind="int", minimum=0, maximum=200000, step=100, readonly=True, advisory=True,
    ),
    "vector.prune_enabled": _spec(
        "vector.prune_enabled", GROUP_CAPACITY, "prune_enabled", "超限时是否自动淘汰", kind="bool",
    ),
    "vector.weight.hard": _spec(
        "vector.weight.hard", GROUP_CAPACITY, "难样本权重", "top1 < easy_floor 时的价值权重",
        minimum=0.5, maximum=5.0, step=0.1,
    ),
    "vector.weight.easy": _spec(
        "vector.weight.easy", GROUP_CAPACITY, "简单样本权重", "top1 ≥ easy_floor 时的价值权重",
        minimum=0.1, maximum=5.0, step=0.1,
    ),
    "vector.backend": _spec(
        "vector.backend", GROUP_ENGINE, "backend", "numpy | hnswlib | faiss（faiss 未安装时不可选）", kind="str",
    ),
    "vector.dim": _spec(
        "vector.dim", GROUP_ENGINE, "dim", "向量维度；换 embedding 需全库重嵌", kind="int",
        minimum=1, maximum=8192, step=1, readonly=True,
    ),
    "vector.hnsw.m": _spec(
        "vector.hnsw.m", GROUP_ENGINE, "hnsw_m", "HNSW M 参数", kind="int", minimum=4, maximum=64, step=1,
    ),
    "vector.hnsw.ef": _spec(
        "vector.hnsw.ef", GROUP_ENGINE, "hnsw_ef", "HNSW 查询 ef", kind="int", minimum=10, maximum=500, step=1,
    ),
    "vector.hnsw.ef_construction": _spec(
        "vector.hnsw.ef_construction", GROUP_ENGINE, "hnsw_ef_construction", "HNSW 构建精度",
        kind="int", minimum=10, maximum=1000, step=10,
    ),
    "vector.write_buffer_max_age": _spec(
        "vector.write_buffer_max_age", GROUP_ENGINE, "write_buffer_max_age", "写缓冲最长滞留秒数",
        minimum=0.5, maximum=60, step=0.5, readonly=True, advisory=True,
    ),
    "vector.write_buffer_max_items": _spec(
        "vector.write_buffer_max_items", GROUP_ENGINE, "write_buffer_max_items", "写缓冲最大条数",
        kind="int", minimum=1, maximum=1000, step=1, readonly=True, advisory=True,
    ),
    "vector.data_dir": _spec(
        "vector.data_dir", GROUP_ENGINE, "data_dir", "JSON 真相源目录", kind="str", readonly=True,
    ),
    "vector.embedding_model": _spec(
        "vector.embedding_model", GROUP_ENGINE, "embedding_model", "向量化模型", kind="str", readonly=True,
    ),
    "vector.default_task": _spec(
        "vector.default_task", GROUP_TASK, "default_task", "未显式传 task 时的命名空间", kind="str",
    ),
    "vector.test_tenant": _spec(
        "vector.test_tenant", GROUP_TASK, "test_tenant", "内置测试租户", kind="str",
    ),
    "vector.test_task": _spec(
        "vector.test_task", GROUP_TASK, "test_task", "内置测试 task", kind="str",
    ),
    "vector.window_size": _spec(
        "vector.window_size", GROUP_TASK, "window_size", "阈值滑窗长度", kind="int",
        minimum=50, maximum=5000, step=50,
    ),
    "vector.min_window": _spec(
        "vector.min_window", GROUP_TASK, "min_window", "重算所需最少样本", kind="int",
        minimum=10, maximum=1000, step=10,
    ),
    "vector.recalc_every": _spec(
        "vector.recalc_every", GROUP_TASK, "recalc_every", "每新增多少样本重算一次", kind="int",
        minimum=10, maximum=500, step=10,
    ),
    "vector.drift_delta": _spec(
        "vector.drift_delta", GROUP_TASK, "drift_delta", "均值漂移触发重算的阈值",
        minimum=0.01, maximum=0.50,
    ),
}


def spec_for(key: str) -> ParamSpec:
    if key in SPECS:
        return SPECS[key]
    # 未显式登记的键：仍生成控件，保证与 properties 键一一对应
    return ParamSpec(
        key=key,
        group="H 其他",
        label=key.removeprefix("vector."),
        kind="str",
        description="未登记的向量层参数",
    )


def coerce(spec: ParamSpec, raw: Any) -> Any:
    """按控件类型转换并校验范围；越界抛 ValueError。"""
    if spec.kind == "bool":
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text not in {"1", "0", "true", "false", "yes", "no", "on", "off"}:
            raise ValueError(f"{spec.key} 不是合法布尔值")
        return text in {"1", "true", "yes", "on"}
    if spec.kind == "int":
        value: Any = int(str(raw).strip())
    elif spec.kind == "float":
        value = float(str(raw).strip())
    else:
        value = str(raw).strip()
    if spec.minimum is not None and float(value) < spec.minimum:
        raise ValueError(f"{spec.key} 低于下限 {spec.minimum}")
    if spec.maximum is not None and float(value) > spec.maximum:
        raise ValueError(f"{spec.key} 高于上限 {spec.maximum}")
    return value


def to_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)

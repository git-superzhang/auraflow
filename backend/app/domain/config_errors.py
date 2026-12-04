"""领域层公共配置异常（P8）。

Agent 与 Skill 共享，避免 skills → agents 的层次倒置依赖。
"""

from __future__ import annotations


class ConfigMissingError(RuntimeError):
    """缺少必要配置（模型 / 外部服务地址）。

    P8：Agent 与 Skill 不内置默认模型或服务；未在配置实例 / 步骤参数中提供时，
    运行期抛出该异常，Worker 会将其转为任务失败并在事件流中提示具体缺哪一项。
    """

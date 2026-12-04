"""Agent 注册表（P8 重构版）。

扫描 `app.domain.agents.<子包>/` 目录，读取模块级 `MANIFEST`（AgentManifest）
与 `create_agent` 工厂。Agent 通过代码包扩展，前端不提供「新建 Agent」入口。
"""

from __future__ import annotations

import importlib
import pkgutil

from app.domain.agents._sdk.base import AgentDeps, AgentManifest, BaseAgent


class UnknownAgentError(KeyError):
    """未注册的 Agent 名称。"""


class AgentRegistry:
    """文件系统扫描 + 内存注册表（启动时 discover 一次，非热加载）。"""

    def __init__(self) -> None:
        self._specs: dict[str, AgentManifest] = {}
        self._factories: dict[str, object] = {}

    def register(self, manifest: AgentManifest, factory: object) -> None:
        if manifest.name in self._specs:
            raise ValueError(f"重复注册 {manifest.name}")
        self._specs[manifest.name] = manifest
        self._factories[manifest.name] = factory

    def discover(self, package: str = "app.domain.agents") -> None:
        """扫描包内的子包，读取模块级 MANIFEST / create_agent。

        P8：每个 Agent 是 `app.domain.agents.<name>/` 目录，目录内
        `__init__.py` 导出 MANIFEST（AgentManifest）与 create_agent。
        以下划线开头的内部模块（如 `_sdk`）一律跳过。
        """
        module = importlib.import_module(package)
        for info in pkgutil.iter_modules(module.__path__):
            # 跳过内部包（_sdk 等内部目录）
            if info.name.startswith("_"):
                continue
            # 子包（pkg=True）—— P8 主路径
            if info.ispkg:
                agent_module = importlib.import_module(f"{package}.{info.name}")
                manifest = getattr(agent_module, "MANIFEST", None)
                factory = getattr(agent_module, "create_agent", None)
                if manifest is None or factory is None:
                    continue
                if manifest.name not in self._specs:
                    self.register(manifest, factory)

    def get_spec(self, name: str) -> AgentManifest:
        try:
            return self._specs[name]
        except KeyError as exc:
            raise UnknownAgentError(name) from exc

    def list_specs(self) -> list[AgentManifest]:
        return [self._specs[name] for name in sorted(self._specs)]

    def instantiate(self, name: str, deps: AgentDeps) -> BaseAgent:
        try:
            factory = self._factories[name]
        except KeyError as exc:
            raise UnknownAgentError(name) from exc
        return factory(deps)  # type: ignore[operator]

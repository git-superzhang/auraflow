"""web_archive_agent：网页批量归档（P7 §6.1）。

用系统 wget 镜像单个网页或站点，保存到 data/archives/{task_id}/。
需要系统已安装 wget。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.web_archive.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import ExecutionMode, ResourceClass, ResourceLevel


class WebArchiveInput(BaseModel):
    urls: list[str] = Field(description="要归档的 URL 列表")
    depth: int = Field(default=1, description="镜像深度（wget --mirror 等价）")
    convert_links: bool = Field(default=True, description="转换链接为本地路径")


class WebArchiveOutput(BaseModel):
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: int = 0
    partial: bool = False
    output_artifact_id: str = ""
    report_artifact_id: str = ""


class WebArchiveAgent(BatchAgent):
    """网页批量归档 Agent（IO 密集，占 io 槽）。"""

    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="web_archive",
        version="0.1.0",
        description="用 wget 批量镜像网页到本地",
        input_schema=WebArchiveInput,
        output_schema=WebArchiveOutput,
        execution_mode=ExecutionMode.ASYNC,
        default_model_profile="fast",
        allow_cloud=False,
        estimated_duration_ms=600_000,
        resource_level=ResourceLevel.MEDIUM,
        resource_class=ResourceClass.IO,
        supports_batch=True,
        provider="builtin",
        min_interval_s=60,
    )

    async def _collect_items(
        self, payload: WebArchiveInput
    ) -> list[tuple[str, dict[str, Any]]]:
        return [(url, {"url": url, "depth": payload.depth, "convert_links": payload.convert_links})
                for url in payload.urls]

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        url = payload["url"]
        depth = payload.get("depth", 1)

        # 检查 wget 是否可用
        if not shutil.which("wget"):
            raise RuntimeError("wget 未安装")

        # 目标目录
        task_id = getattr(deps, "_task_id", None) or "archive"
        archive_root = Path("data/archives") / task_id
        archive_root.mkdir(parents=True, exist_ok=True)

        cmd = [
            "wget",
            "--mirror" if depth > 1 else "--page-requisites",
            "--convert-links" if payload.get("convert_links") else "",
            "--adjust-extension",
            "--no-parent",
            "--tries=3",
            "--timeout=30",
            "-P", str(archive_root),
            url,
        ]
        # 移除空参数
        cmd = [c for c in cmd if c]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
            if proc.returncode != 0:
                raise RuntimeError(f"wget 返回 {proc.returncode}: {stderr.decode(errors='ignore')[:200]}")

            # 计算归档文件数
            files = list(archive_root.rglob("*"))
            size = sum(f.stat().st_size for f in files if f.is_file())

            return {
                "url": url,
                "returncode": proc.returncode,
                "files": len(files),
                "size_bytes": size,
            }
        except asyncio.TimeoutError:
            raise RuntimeError("归档超时")



SPEC = WebArchiveAgent.spec
create_agent = WebArchiveAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC

"""结构化输出校验（docs/03-模块/模型网关.md §7）。

`OutputVerifier` 负责去除 ```json / ``` 代码围栏，并按 Pydantic Schema 校验；
`ModelGateway.complete_json` 负责「校验失败重试一次，仍失败则降级」。
"""

from __future__ import annotations

from typing import TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class OutputValidationError(RuntimeError):
    """结构化输出校验失败。"""

    def __init__(self, raw: str, message: str = "结构化输出校验失败") -> None:
        self.raw = raw
        super().__init__(message)


class OutputVerifier:
    """去 code fence + Schema 校验。"""

    @staticmethod
    def _strip_code_fence(raw: str) -> str:
        """移除包裹 JSON 的 ``` / ```json 代码围栏。"""
        text = (raw or "").strip()
        if not text.startswith("```"):
            return text
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        return "\n".join(lines).strip()

    def verify_json(self, raw: str, schema: type[T]) -> T:
        """校验单个 JSON 输出；失败抛 OutputValidationError。"""
        text = self._strip_code_fence(raw)
        try:
            return schema.model_validate_json(text)
        except ValidationError as exc:
            raise OutputValidationError(raw, f"结构化输出不符合 {schema.__name__}") from exc

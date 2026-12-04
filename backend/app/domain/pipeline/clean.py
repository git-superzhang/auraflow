"""网页清洗 + less-tokens（docs/03-模块/搜索管线.md §6）。

纯字符串操作，无 AI 参与：优先 trafilatura 提取正文，失败时用 selectolax + 正则降级；
单页清洗失败降级搜索摘要，并标记 `evidence_level=low`。
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from enum import Enum

from pydantic import BaseModel

from app.config import get_config
from app.domain.pipeline.fetch import RawPage
from app.infra.search import SearchResult

logger = logging.getLogger(__name__)

_BLOCK_TAGS = ("script", "style", "nav", "footer", "aside", "form", "svg", "noscript")


class EvidenceLevel(str, Enum):
    HIGH = "high"
    LOW = "low"


class CleanedPage(BaseModel):
    """清洗后的页面（docs/01-产品/术语表.md §5）。"""

    source_id: int
    title: str
    url: str
    published_at: str | None = None
    text: str
    evidence_level: EvidenceLevel


class CleanService:
    """正文提取 + 去噪 + 空白合并 + 长度截断。"""

    def __init__(
        self,
        *,
        max_chars_per_page: int | None = None,
        min_chars_per_page: int | None = None,
        total_context_max: int | None = None,
    ) -> None:
        cfg = get_config()
        self.max_chars_per_page = max_chars_per_page or cfg.get_int(
            "search.clean.max_chars_per_page", 2500
        )
        self.min_chars_per_page = min_chars_per_page or cfg.get_int(
            "search.clean.min_chars_per_page", 1500
        )
        self.total_context_max = total_context_max or cfg.get_int(
            "search.clean.total_context_max", 4000
        )

    def clean(self, page: RawPage, result: SearchResult, *, source_id: int) -> CleanedPage:
        """清洗单页；正文为空时降级为搜索摘要（low）。"""
        text = ""
        if page.html:
            text = self._extract_main(page.html)
        text = self._normalize(text)

        level = EvidenceLevel.HIGH
        if not text:
            text = self._normalize(result.snippet)
            level = EvidenceLevel.LOW

        return CleanedPage(
            source_id=source_id,
            title=result.title,
            url=result.url,
            published_at=result.published_at,
            text=text[: self.max_chars_per_page],
            evidence_level=level,
        )

    def clean_many(
        self,
        pages: list[RawPage],
        results: list[SearchResult],
    ) -> list[CleanedPage]:
        """批量清洗并按总上下文上限裁剪（超出时从后往前截断）。"""
        if len(pages) != len(results):
            raise ValueError("pages 与 results 数量必须一致")
        cleaned = [
            self.clean(page, result, source_id=index)
            for index, (page, result) in enumerate(zip(pages, results))
        ]

        remaining = self.total_context_max
        budgeted: list[CleanedPage] = []
        for item in cleaned:
            if remaining <= 0:
                break
            text = item.text[:remaining]
            remaining -= len(text)
            if text:
                budgeted.append(item.model_copy(update={"text": text}))
        return budgeted

    def _extract_main(self, html: str) -> str:
        """trafilatura 优先，失败回退 selectolax + 正则。

        提取前先移除 script/style/nav/footer/aside/form/svg/noscript 噪声块，
        避免导航文本进入正文。
        """
        cleaned_html = self._strip_block_nodes(html)
        try:
            import trafilatura

            text = trafilatura.extract(
                cleaned_html, include_comments=False, include_tables=False
            )
            if text:
                return text
        except Exception as exc:  # 第三方解析器异常不影响管线
            logger.warning(
                "clean_trafilatura_failed",
                extra={"event": "clean_trafilatura_failed", "error_type": type(exc).__name__},
            )

        try:
            from selectolax.parser import HTMLParser

            tree = HTMLParser(cleaned_html)
            for selector in _BLOCK_TAGS:
                for node in tree.css(selector):
                    node.decompose()
            target = tree.body or tree.root
            return target.text(separator="\n") if target is not None else ""
        except Exception as exc:
            logger.warning(
                "clean_selectolax_failed",
                extra={"event": "clean_selectolax_failed", "error_type": type(exc).__name__},
            )
            return self._extract_by_regex(cleaned_html)

    @staticmethod
    def _strip_block_nodes(html: str) -> str:
        return re.sub(
            r"(?is)<(script|style|nav|footer|aside|form|svg|noscript)\b.*?</\1>", " ", html
        )

    @staticmethod
    def _extract_by_regex(html: str) -> str:
        text = re.sub(
            r"(?is)<(script|style|nav|footer|aside|form|svg|noscript)\b.*?</\1>", " ", html
        )
        text = re.sub(r"(?is)<!--.*?-->", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        return html_lib.unescape(text)

    @staticmethod
    def _normalize(text: str) -> str:
        """合并空白、去空行、去重复行。"""
        if not text:
            return ""
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[ \t\f\v]+", " ", text)
        lines: list[str] = []
        seen: set[str] = set()
        for raw_line in text.split("\n"):
            line = raw_line.strip()
            if not line or line in seen:
                continue
            seen.add(line)
            lines.append(line)
        return "\n".join(lines).strip()

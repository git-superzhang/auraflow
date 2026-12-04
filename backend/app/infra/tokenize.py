"""中英混排分词（字符 bigram），搜索管线 BM25 与知识库 FTS5 共用。

规则（两个使用方必须完全一致，否则查询与索引的 token 对不上）：

- ASCII 字母/数字/下划线：连续串整体小写成一个 token（`qwen3`、`vectorstore`）；
- 连续汉字：切字符二元组（`今天北京` → `今天 天北 北京`）；单字串保留单字；
- 其它字符（标点、空白、全角符号）一律作分隔符丢弃。

不引入词法级分词（如 jieba），因此对型号、专名、中英混排免疫 OOV；
代价是高频二元组噪声，由 BM25 的 IDF 自然压制。

注意：FTS5 默认 unicode61 tokenizer 会把整段连续汉字视为**一个** token，
所以调用方必须先把文本经 `tokenized_text` 转成空格分隔的 token 串再入库。
"""

from __future__ import annotations

_CJK_START = "\u4e00"
_CJK_END = "\u9fff"


def tokenize(text: str) -> list[str]:
    """把文本切成 token 序列（汉字二元组 + ASCII 整词）。"""
    tokens: list[str] = []
    buf: list[str] = []
    in_cjk = False

    def flush() -> None:
        nonlocal buf
        if not buf:
            return
        if in_cjk:
            if len(buf) == 1:
                tokens.append(buf[0])
            else:
                tokens.extend(buf[i] + buf[i + 1] for i in range(len(buf) - 1))
        else:
            tokens.append("".join(buf))
        buf = []

    for ch in text:
        if _CJK_START <= ch <= _CJK_END:
            if buf and not in_cjk:
                flush()
            in_cjk = True
            buf.append(ch)
        elif ch.isascii() and (ch.isalnum() or ch == "_"):
            if buf and in_cjk:
                flush()
            in_cjk = False
            buf.append(ch.lower())
        else:
            flush()
    flush()
    return tokens


def tokenized_text(text: str) -> str:
    """FTS5 入库文本：token 以空格分隔，供 unicode61 逐词建索引。"""
    return " ".join(tokenize(text))


def build_match_query(text: str, *, max_terms: int = 32) -> str:
    """构造安全的 FTS5 MATCH 表达式：去重后逐 token 引号包裹并 OR。"""
    unique: list[str] = []
    seen: set[str] = set()
    for token in tokenize(text):
        if token in seen:
            continue
        seen.add(token)
        unique.append(token)
        if len(unique) >= max_terms:
            break
    return " OR ".join(f'"{token}"' for token in unique)

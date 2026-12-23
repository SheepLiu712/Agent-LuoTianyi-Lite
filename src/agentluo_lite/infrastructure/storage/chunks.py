"""旧档导入与在线写入共享的分块和分词格式。"""
import re

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_ALNUM_RE = re.compile(r"[a-z0-9]+")
CHUNKER_VERSION = "lite-chunker-v1"
TOKENIZER_VERSION = "cjk-bigram-v1"
CHUNK_MAX_CHARS = 1600
CHUNK_OVERLAP = 160

def tokenize(text: str) -> list[str]:
    lowered = (text or "").lower()
    tokens: list[str] = []
    for run in _CJK_RE.findall(lowered):
        tokens.extend(run)
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    tokens.extend(_ALNUM_RE.findall(lowered))
    return tokens


def split_content(text: str, *, max_chars: int = CHUNK_MAX_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    content = (text or "").strip()
    if not content:
        return []
    if len(content) <= max_chars:
        return [content]
    pieces: list[str] = []
    start = 0
    total = len(content)
    while start < total:
        end = min(total, start + max_chars)
        piece = content[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return pieces

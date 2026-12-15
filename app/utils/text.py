from __future__ import annotations

import re

# LLM 偶尔会在评语前加上元信息标签：'【四段式评语】xxx' 或 '四段式评语：xxx'
_BRACKET_LABEL = re.compile(r'^【\s*([^】]{1,24})\s*】\s*')
_PREFIX_LABEL = re.compile(r'^(?:四段式?(?:鼓励)?评语|评语)\s*[：:]\s*')


def strip_comment_label(comment: str | None) -> str:
    """去掉评语前的元信息标签（【四段式评语】/四段式评语：），正文小标题（【目标认知】等）保留。"""
    text = (comment or '').strip()
    match = _BRACKET_LABEL.match(text)
    if match and any(k in match.group(1) for k in ('评语', '评价', '四段')):
        return text[match.end():].lstrip()
    match = _PREFIX_LABEL.match(text)
    if match:
        return text[match.end():].lstrip()
    return text

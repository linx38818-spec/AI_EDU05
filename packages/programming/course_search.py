"""课题 01 正式接口接入前的本地课程讲义检索。"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from packages.core.config import ROOT
from packages.rag.store import chunk_text, strip_meta
from packages.tools.lexmatch import Doc, Index


# 只收录仓库内经过选取的课程讲义，不扫描数据库或动态目录。
COURSE_REFS = {
    "G18Z21022": ("course_backprop.md", "course_eval.md", "course_leakage.md"),
}
KB_DIR = Path("data/seed/kb")


@dataclass
class CourseMaterialHit:
    title: str
    excerpt: str
    kp_codes: list[str]
    source: str
    chunk: int
    score: float


@dataclass
class CourseSearchResult:
    status: Literal["ok", "not_found"]
    course_code: str
    hits: list[CourseMaterialHit]
    evidence_count: int
    confidence: None = None
    backend: Literal["local_course_notes"] = "local_course_notes"


def search_local_materials(course_code: str, query: str, limit: int) -> CourseSearchResult:
    """从已获准课程的固定讲义中抽取原文片段。"""
    chunks = {}
    for ref in COURSE_REFS.get(course_code, ()):
        relative_path = KB_DIR / ref
        raw = (ROOT / relative_path).read_text(encoding="utf-8")
        body = strip_meta(raw)
        heading = re.search(r"^#\s+(.+)$", body, flags=re.M)
        title = heading.group(1) if heading else relative_path.stem
        tag = re.search(r"^<!--\s*kp:\s*(.*?)\s*-->$", raw, flags=re.M)
        kp_codes = [code.strip() for code in tag.group(1).split(",")] if tag else []
        for number, excerpt in enumerate(chunk_text(body), start=1):
            chunks[(ref, number)] = (title, excerpt, kp_codes, relative_path.as_posix())

    index = Index([Doc(key, value[1]) for key, value in chunks.items()])
    hits = [
        CourseMaterialHit(*chunks[hit.key], hit.key[1], hit.score)
        for hit in index.search(query, top_k=limit)
    ]
    return CourseSearchResult("ok" if hits else "not_found", course_code, hits, len(hits))

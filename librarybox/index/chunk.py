"""Per-source chunking. Wiki splits; procedures stay whole."""
from __future__ import annotations

from dataclasses import dataclass

# HANDOFF P1: wiki chunks target ~250–400 tokens. Word count is the stand-in
# until we pin a tokenizer; do not swap this independently of the embedder.
WIKI_MIN_TOKENS = 250
WIKI_MAX_TOKENS = 400


@dataclass(frozen=True)
class Chunk:
    text: str
    article_title: str
    section_path: str
    source_zim: str
    zim_article_url: str
    domain: str


def token_count(text: str) -> int:
    return len((text or "").split())


def _prefixed(title: str, section: str, body: str) -> str:
    head = f"{title} › {section}" if section else title
    return f"{head}\n{body.strip()}"


def chunk_wiki(
    *,
    title: str,
    sections: list[tuple[str, str]],
    source_zim: str,
    zim_article_url: str,
    domain: str,
) -> list[Chunk]:
    """Split at paragraphs, pack ~250–400 tokens, prepend Title › Section."""
    out: list[Chunk] = []
    for section, body in sections:
        paras = [p.strip() for p in body.split("\n\n") if p.strip()]
        if not paras:
            paras = [body.strip()] if body.strip() else []
        buf: list[str] = []
        n = 0
        for para in paras:
            pt = token_count(para)
            if buf and n + pt > WIKI_MAX_TOKENS and n >= WIKI_MIN_TOKENS:
                out.append(Chunk(
                    text=_prefixed(title, section, " ".join(buf)),
                    article_title=title, section_path=section,
                    source_zim=source_zim, zim_article_url=zim_article_url,
                    domain=domain,
                ))
                buf, n = [para], pt
            else:
                buf.append(para)
                n += pt
        if buf:
            out.append(Chunk(
                text=_prefixed(title, section, " ".join(buf)),
                article_title=title, section_path=section,
                source_zim=source_zim, zim_article_url=zim_article_url,
                domain=domain,
            ))
    return out


def chunk_procedure(
    *,
    title: str,
    sections: list[tuple[str, str]],
    source_zim: str,
    zim_article_url: str,
    domain: str,
) -> list[Chunk]:
    """Keep each procedure section whole — never split a numbered how-to."""
    out: list[Chunk] = []
    for section, body in sections:
        body = body.strip()
        if not body:
            continue
        out.append(Chunk(
            text=_prefixed(title, section, body),
            article_title=title, section_path=section,
            source_zim=source_zim, zim_article_url=zim_article_url,
            domain=domain,
        ))
    return out


def chunk_article(kind: str, **kwargs) -> list[Chunk]:
    if kind == "procedure":
        return chunk_procedure(**kwargs)
    if kind == "wiki":
        return chunk_wiki(**kwargs)
    raise ValueError(f"unknown chunk kind {kind!r} (expected wiki|procedure)")

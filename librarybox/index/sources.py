"""Article sources: fixture HTML now, python-libzim when a real .zim is present."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from librarybox.index.clean import clean_html, flattened_text
from librarybox.index.prune import prune_reason
from librarybox.kiwix_library import article_url


@dataclass(frozen=True)
class Article:
    domain: str
    source_zim: str
    title: str
    zim_article_url: str
    html: str
    chunking: str  # wiki | procedure


def load_manifest(path: Path) -> list[Article]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    root = Path(path).parent
    articles: list[Article] = []
    for src in data.get("sources") or []:
        domain = src["domain"]
        source_zim = src.get("source_zim") or f"{domain}.zim"
        chunking = src.get("chunking") or "wiki"
        for art in src.get("articles") or []:
            html_path = root / art["path"]
            articles.append(Article(
                domain=domain,
                source_zim=source_zim,
                title=art["title"],
                zim_article_url=art.get("url") or f"/kiwix/{domain}/A/{art['title']}",
                html=html_path.read_text(encoding="utf-8"),
                chunking=chunking,
            ))
    return articles


def iter_zim(path: Path, domain: str, chunking: str, limit: int | None = None) -> list[Article]:
    """Stream HTML articles from a ZIM. Requires the `libzim` package
    (PyPI project name is `libzim`, importing as `libzim.reader`/`libzim.writer`;
    older docs call it "python-libzim" — same project).
    """
    try:
        from libzim.reader import Archive  # type: ignore
    except ImportError as e:
        raise RuntimeError(
            "libzim is not installed. Index a fixture manifest, "
            "or pip install libzim on the build machine."
        ) from e
    archive = Archive(str(path))
    out: list[Article] = []
    n = int(getattr(archive, "all_entry_count", getattr(archive, "entry_count", 0)))
    getter = getattr(archive, "_get_entry_by_id", None) or getattr(archive, "get_entry_by_id", None)
    if getter is None:
        raise RuntimeError("this libzim build cannot iterate entries by id")
    source_zim = Path(path).name
    for i in range(n):
        if limit is not None and len(out) >= limit:
            break
        try:
            entry = getter(i)
        except Exception:
            continue
        # Skip redirects (e.g. the mainPage alias) and non-article entries
        # (Counter, listing/*, title/xapian, etc. live in the same id space).
        if getattr(entry, "is_redirect", False):
            continue
        try:
            item = entry.get_item()
        except Exception:
            continue
        mime = (getattr(item, "mimetype", "") or "").split(";")[0].strip().lower()
        if mime not in {"text/html", "text/html;charset=utf-8"}:
            continue
        raw = bytes(item.content)
        html = raw.decode("utf-8", errors="ignore")
        title = getattr(entry, "title", None) or Path(entry.path).name
        # Book name and namespace both come from one place: the same helper
        # the installer uses to name books in library.xml, so a link and the
        # served book cannot disagree (see librarybox.kiwix_library).
        url = article_url(domain, entry.path)
        out.append(Article(
            domain=domain, source_zim=source_zim, title=title,
            zim_article_url=url, html=html, chunking=chunking,
        ))
    return out


def prepare(article: Article) -> tuple[Article, list[tuple[str, str]]] | None:
    """Clean + prune. Returns None if the article should not be indexed."""
    sections = clean_html(article.html)
    reason = prune_reason(article.title, flattened_text(sections))
    if reason:
        return None
    return article, sections

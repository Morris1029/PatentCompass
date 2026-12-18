"""Public research sources remain separate from imported patent counts."""
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
import hashlib

from sqlalchemy import select

from app.errors import AppError
from app.files import store_bytes
from app.models import Material, MaterialBlock, Project
from app.public_http import download_public
from app.resource_service import owned


class SourceHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.in_title, self.title, self.published_at = 0, False, [], None
        self.parts, self.buffer = [], []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag in {"script", "style", "nav", "footer", "noscript"}:
            self.skip += 1
        if tag == "title":
            self.in_title = True
        if tag == "meta" and values.get("property", values.get("name", "")) in {
                "article:published_time", "date", "pubdate", "publishdate", "publication_date"}:
            self.published_at = values.get("content") or self.published_at
        if tag in {"p", "div", "h1", "h2", "h3", "li", "tr", "br"}:
            self.flush()

    def handle_endtag(self, tag):
        if tag in {"script", "style", "nav", "footer", "noscript"} and self.skip:
            self.skip -= 1
        if tag == "title":
            self.in_title = False
        if tag in {"p", "div", "h1", "h2", "h3", "li", "tr"}:
            self.flush()

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.skip:
            self.buffer.append(data)

    def flush(self):
        value = " ".join(" ".join(self.buffer).split())
        if value:
            self.parts.append(value)
        self.buffer = []


def search_sources(project_id, query, limit):
    from app.model_provider import search_web
    result = search_web(query)
    return {"project_id": str(project_id), "query": query, "summary": result["summary"],
            "sources": [{**row, "read_status": "snippet"} for row in result["sources"][:limit]],
            "note": "搜索摘要尚未核验正文；需要引用时请调用 read_web_source。"}


def read_source(session, request):
    project = owned(session, Project, request.project_id)
    data, media_type, url = download_public(request.url)
    digest = hashlib.sha256(data).hexdigest()
    previous = session.scalar(select(Material).where(Material.project_id == project.id,
        Material.source_metadata["url"].astext == url, Material.source_metadata["sha256"].astext == digest))
    if previous:
        return source_result(session, previous, request.offset, request.limit)
    if "pdf" in media_type or data.startswith(b"%PDF-"):
        from pypdf import PdfReader
        try:
            reader = PdfReader(BytesIO(data))
            blocks = [{"text": page.extract_text() or "", "location": {"url": url, "page": index}}
                      for index, page in enumerate(reader.pages, 1)]
        except Exception as error:
            raise AppError(422, "SOURCE_PDF_INVALID", "无法提取该 PDF 的正文") from error
        title, published_at, suffix = request.title or "PDF 研究资料", None, ".pdf"
    elif "html" in media_type or "text/plain" in media_type:
        parser = SourceHTML()
        # Meta charset is common on older government websites.
        import re
        charset = re.search(br'charset\s*=\s*["\']?([\w-]+)', data[:8192], re.I)
        encoding = charset.group(1).decode("ascii") if charset else "utf-8"
        try:
            parser.feed(data.decode(encoding, errors="replace"))
        except LookupError:
            parser.feed(data.decode("utf-8", errors="replace"))
        parser.flush()
        blocks = [{"text": part, "location": {"url": url, "paragraph": index}}
                  for index, part in enumerate(parser.parts, 1)]
        title, published_at, suffix = request.title or "".join(parser.title).strip() or url, parser.published_at, ".html"
    else:
        raise AppError(422, "SOURCE_TYPE_UNSUPPORTED", "联网资料仅支持网页正文或 PDF")
    blocks = [block for block in blocks if block["text"].strip()]
    if not blocks:
        raise AppError(422, "SOURCE_TEXT_UNAVAILABLE", "该来源没有可提取正文，不能将搜索摘要当作已读原文")
    source = store_bytes(session, data, "web-source" + suffix, "web-source", project_id=project.id)
    material = Material(project_id=project.id, file_id=source.id, status="ready", source_metadata={
        "origin": "web", "url": url, "requested_url": request.url, "title": title, "published_at": published_at,
        "retrieved_at": datetime.now(timezone.utc).isoformat(), "sha256": digest, "read_status": "full_text"})
    session.add(material)
    session.flush()
    for index, block in enumerate(blocks, 1):
        session.add(MaterialBlock(material_id=material.id, ordinal=index, kind="source_text", **block,
            text_sha256=hashlib.sha256(block["text"].encode()).hexdigest()))
    session.flush()
    return source_result(session, material, request.offset, request.limit)


def source_result(session, material, offset=0, limit=12):
    blocks = session.scalars(select(MaterialBlock).where(MaterialBlock.material_id == material.id)
                             .order_by(MaterialBlock.ordinal)).all()
    return {"material_id": material.id, "source_metadata": material.source_metadata, "total_blocks": len(blocks),
            "next_offset": offset + limit if len(blocks) > offset + limit else None,
            "blocks": [{"id": row.id, "text": row.text, "location": row.location, "sha256": row.text_sha256}
                       for row in blocks[offset:offset + limit]]}

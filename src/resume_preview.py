"""Pure generation of bounded PNG previews for PDF resumes."""
from __future__ import annotations


def pdf_preview_pages(pdf_bytes: bytes, *, max_pages: int = 10) -> list[bytes]:
    """Return PNG pages without persisting files or contacting external services.

    Oversized pages (dimension-bomb defense) are skipped rather than rendered.
    """
    import fitz

    import file_security

    scale = 1.25
    document = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        pages: list[bytes] = []
        for index in range(min(len(document), max(1, min(int(max_pages), 10)))):
            page = document.load_page(index)
            try:
                rect = page.rect
                file_security.assert_safe_render_area(rect.width, rect.height, scale)
            except file_security.FileSecurityError:
                continue
            pages.append(page.get_pixmap(
                matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png"))
        return pages
    finally:
        document.close()


__all__ = ["pdf_preview_pages"]

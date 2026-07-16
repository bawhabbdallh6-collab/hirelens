"""Pure generation of bounded PNG previews for PDF resumes."""
from __future__ import annotations


def pdf_preview_pages(pdf_bytes: bytes, *, max_pages: int = 10) -> list[bytes]:
    """Return PNG pages without persisting files or contacting external services."""
    import fitz

    document = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        return [
            document.load_page(index).get_pixmap(
                matrix=fitz.Matrix(1.25, 1.25), alpha=False).tobytes("png")
            for index in range(min(len(document), max(1, min(int(max_pages), 10))))
        ]
    finally:
        document.close()


__all__ = ["pdf_preview_pages"]

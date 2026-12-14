"""文件摄取测试：类型识别 / 提取 / 安全保存（app/file_ingest.py）。"""
import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app.services import file_ingest# noqa: E402
from app.services.file_ingest import ingest_file  # noqa: E402


def _docx_bytes(text: str) -> bytes:
    """用标准库造一个最小 docx（word/document.xml + [Content_Types].xml）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("word/document.xml",
                   f'<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   f'<w:body>{"".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in text.splitlines())}'
                   f"</w:body></w:document>")
    return buf.getvalue()


def _xlsx_bytes(rows) -> bytes:
    """最小 xlsx：sharedStrings + 一个 sheet。"""
    buf = io.BytesIO()
    flat = [c for row in rows for c in row]
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("xl/sharedStrings.xml",
                   '<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   + "".join(f"<si><t>{s}</t></si>" for s in flat) + "</sst>")
        # 按行包 <row>，单元格 t="s" 引用 sharedStrings 索引
        grouped = "".join(
            f"<row r=\"{i}\">" + "".join(
                f'<c r="{chr(65+j)}{i}" t="s"><v>{(i-1) * len(rows[0]) + j}</v></c>'
                for j in range(len(row))) + "</row>"
            for i, row in enumerate(rows, 1))
        z.writestr("xl/worksheets/sheet1.xml",
                   '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   f"<sheetData>{grouped}</sheetData></worksheet>")
    return buf.getvalue()


class TestExtract:
    def test_text_file(self, tmp_path):
        f = ingest_file("你好，世界".encode("utf-8"), "note.txt", "t1", tmp_path)
        assert f.kind == "text" and "你好" in f.preview
        assert Path(f.path).read_text(encoding="utf-8") == "你好，世界"

    def test_long_text_truncated(self, tmp_path):
        data = ("x" * (file_ingest.PREVIEW_CHARS + 5000)).encode()
        f = ingest_file(data, "big.log", "t1", tmp_path)
        assert len(f.preview) <= file_ingest.PREVIEW_CHARS
        assert "较长" in f.note

    def test_docx_extract(self, tmp_path):
        f = ingest_file(_docx_bytes("第一段\n第二段：项目进展"), "报告.docx", "t1", tmp_path)
        assert f.kind == "office"
        assert "第一段" in f.preview and "项目进展" in f.preview

    def test_xlsx_extract(self, tmp_path):
        f = ingest_file(_xlsx_bytes([["姓名", "城市"], ["张三", "北京"]]), "数据.xlsx", "t1", tmp_path)
        assert f.kind == "office"
        assert "姓名" in f.preview and "北京" in f.preview

    def test_pdf_extract(self, tmp_path):
        # 用 fpdf2 造真实文本 PDF
        from fpdf import FPDF
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("helvetica", size=14)
        pdf.cell(text="Hello PDF 2026")
        data = bytes(pdf.output())
        f = ingest_file(data, "doc.pdf", "t1", tmp_path)
        assert f.kind == "pdf"
        assert "Hello PDF" in f.preview

    def test_image_meta(self, tmp_path):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + (100).to_bytes(4, "big") + (200).to_bytes(4, "big")
        f = ingest_file(png, "pic.png", "t1", tmp_path)
        assert f.kind == "image" and "100" in f.preview and "200" in f.preview
        assert "无视觉" in f.note

    def test_binary_fallback(self, tmp_path):
        f = ingest_file(b"\x00\x01\x02\xff\xfe", "blob.bin", "t1", tmp_path)
        assert f.kind == "binary"

    def test_oversize_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="上限"):
            ingest_file(b"a" * (file_ingest.MAX_BYTES + 1), "big.bin", "t1", tmp_path)

    def test_path_traversal_name_sanitized(self, tmp_path):
        f = ingest_file(b"x", "../../evil.txt", "t1", tmp_path)
        assert ".." not in f.name and "/" not in f.name
        assert (tmp_path / "uploads" / "t1" / f.name).exists()

    def test_duplicate_name_no_overwrite(self, tmp_path):
        a = ingest_file(b"one", "same.txt", "t1", tmp_path)
        b = ingest_file(b"two", "same.txt", "t1", tmp_path)
        assert a.path != b.path
        assert Path(a.path).read_bytes() == b"one"
        assert Path(b.path).read_bytes() == b"two"

    def test_saved_under_workdir_uploads(self, tmp_path):
        f = ingest_file(b"hi", "a.txt", "th-1", tmp_path)
        assert str(f.path).replace("\\", "/").startswith(str(tmp_path).replace("\\", "/") + "/uploads/th-1/")


class TestAttachmentPrompt:
    def test_prompt_includes_meta_and_preview(self):
        from app.services.file_ingest import attachment_to_prompt
        p = attachment_to_prompt({"name": "r.txt", "kind": "text", "size": 9,
                                  "path": "D:/ws/uploads/r.txt", "preview": "内容abc"})
        assert "[附件]" in p and "r.txt" in p and "内容abc" in p and "read_file" in p

    def test_flatten_msg_content_array(self):
        from app.services.file_ingest import attachment_to_prompt
        parts = [attachment_to_prompt({"name": "a.csv", "kind": "text", "path": "P/a.csv", "preview": "1,2"})]
        assert "a.csv" in "\n".join(parts)

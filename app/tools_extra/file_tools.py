"""app/tools_extra/file_tools.py — 高级文件处理工具集。

提供 PDF、Excel、Word、图片 OCR 等高级文件处理工具。
按需启用，不增加默认依赖。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional


# ============================================================================
# PDF 处理工具
# ============================================================================

def read_pdf(file_path: str, pages: Optional[str] = None) -> Dict[str, Any]:
    """读取 PDF 文件内容。

    Args:
        file_path: PDF 文件路径
        pages: 页码范围，如 "1-5"、"1,3,5"，None 表示全部

    Returns:
        PDF 内容字典
    """
    try:
        import PyPDF2

        if not os.path.exists(file_path):
            return {"success": False, "error": f"文件不存在: {file_path}"}

        with open(file_path, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            total_pages = len(reader.pages)

            # 解析页码范围
            page_numbers = _parse_page_range(pages, total_pages)

            # 提取文本
            text_parts = []
            for page_num in page_numbers:
                if 0 <= page_num < total_pages:
                    page = reader.pages[page_num]
                    text = page.extract_text()
                    if text:
                        text_parts.append(f"--- 第 {page_num + 1} 页 ---\n{text}")

            return {
                "success": True,
                "file_path": file_path,
                "total_pages": total_pages,
                "extracted_pages": len(page_numbers),
                "text": "\n\n".join(text_parts),
            }

    except ImportError:
        return {"success": False, "error": "需要安装 PyPDF2 库。请运行 pip install PyPDF2"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


def get_pdf_info(file_path: str) -> Dict[str, Any]:
    """获取 PDF 文件信息。

    Args:
        file_path: PDF 文件路径

    Returns:
        PDF 信息字典
    """
    try:
        import PyPDF2

        if not os.path.exists(file_path):
            return {"success": False, "error": f"文件不存在: {file_path}"}

        with open(file_path, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            info = reader.metadata

            return {
                "success": True,
                "file_path": file_path,
                "file_size": os.path.getsize(file_path),
                "total_pages": len(reader.pages),
                "title": info.title if info else None,
                "author": info.author if info else None,
                "subject": info.subject if info else None,
                "creator": info.creator if info else None,
                "producer": info.producer if info else None,
            }

    except ImportError:
        return {"success": False, "error": "需要安装 PyPDF2 库"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


# ============================================================================
# Excel 处理工具
# ============================================================================

def read_excel(file_path: str, sheet_name: Optional[str] = None, max_rows: int = 100) -> Dict[str, Any]:
    """读取 Excel 文件内容。

    Args:
        file_path: Excel 文件路径
        sheet_name: 工作表名称，None 表示第一个工作表
        max_rows: 最大读取行数

    Returns:
        Excel 内容字典
    """
    try:
        import openpyxl

        if not os.path.exists(file_path):
            return {"success": False, "error": f"文件不存在: {file_path}"}

        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)

        # 获取工作表
        if sheet_name:
            if sheet_name not in wb.sheetnames:
                return {"success": False, "error": f"工作表不存在: {sheet_name}", "available_sheets": wb.sheetnames}
            ws = wb[sheet_name]
        else:
            ws = wb.active
            sheet_name = ws.title

        # 读取数据
        rows = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= max_rows:
                break
            rows.append(list(row))

        wb.close()

        return {
            "success": True,
            "file_path": file_path,
            "sheet_name": sheet_name,
            "available_sheets": wb.sheetnames if hasattr(wb, 'sheetnames') else [sheet_name],
            "row_count": len(rows),
            "column_count": len(rows[0]) if rows else 0,
            "data": rows,
            "truncated": len(rows) >= max_rows,
        }

    except ImportError:
        return {"success": False, "error": "需要安装 openpyxl 库。请运行 pip install openpyxl"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


def list_excel_sheets(file_path: str) -> Dict[str, Any]:
    """列出 Excel 文件中的所有工作表。

    Args:
        file_path: Excel 文件路径

    Returns:
        工作表列表
    """
    try:
        import openpyxl

        if not os.path.exists(file_path):
            return {"success": False, "error": f"文件不存在: {file_path}"}

        wb = openpyxl.load_workbook(file_path, read_only=True)
        sheets = []
        for name in wb.sheetnames:
            ws = wb[name]
            sheets.append({
                "name": name,
                "max_row": ws.max_row,
                "max_column": ws.max_column,
            })
        wb.close()

        return {"success": True, "file_path": file_path, "sheets": sheets, "count": len(sheets)}

    except ImportError:
        return {"success": False, "error": "需要安装 openpyxl 库"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


# ============================================================================
# Word 处理工具
# ============================================================================

def read_word(file_path: str) -> Dict[str, Any]:
    """读取 Word 文档内容。

    Args:
        file_path: Word 文件路径

    Returns:
        Word 内容字典
    """
    try:
        from docx import Document

        if not os.path.exists(file_path):
            return {"success": False, "error": f"文件不存在: {file_path}"}

        doc = Document(file_path)

        # 提取段落
        paragraphs = []
        for para in doc.paragraphs:
            if para.text.strip():
                paragraphs.append({
                    "text": para.text,
                    "style": para.style.name if para.style else None,
                })

        # 提取表格
        tables = []
        for table in doc.tables:
            table_data = []
            for row in table.rows:
                table_data.append([cell.text for cell in row.cells])
            tables.append(table_data)

        return {
            "success": True,
            "file_path": file_path,
            "paragraph_count": len(paragraphs),
            "table_count": len(tables),
            "paragraphs": paragraphs,
            "tables": tables,
            "full_text": "\n".join(p["text"] for p in paragraphs),
        }

    except ImportError:
        return {"success": False, "error": "需要安装 python-docx 库。请运行 pip install python-docx"}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


# ============================================================================
# 图片 OCR 工具
# ============================================================================

def ocr_image(file_path: str, language: str = "chi_sim+eng") -> Dict[str, Any]:
    """对图片进行 OCR 文字识别。

    Args:
        file_path: 图片文件路径
        language: 识别语言（chi_sim=简体中文, eng=英文）

    Returns:
        OCR 识别结果
    """
    try:
        import pytesseract
        from PIL import Image

        if not os.path.exists(file_path):
            return {"success": False, "error": f"文件不存在: {file_path}"}

        img = Image.open(file_path)
        text = pytesseract.image_to_string(img, lang=language)

        return {
            "success": True,
            "file_path": file_path,
            "image_size": img.size,
            "image_mode": img.mode,
            "language": language,
            "text": text.strip(),
            "char_count": len(text.strip()),
        }

    except ImportError:
        return {
            "success": False,
            "error": "需要安装 pytesseract 和 Pillow 库，以及 Tesseract OCR 引擎。",
            "hint": "pip install pytesseract Pillow，并安装 Tesseract: https://github.com/UB-Mannheim/tesseract/wiki",
        }
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


# ============================================================================
# 辅助函数
# ============================================================================

def _parse_page_range(page_str: Optional[str], total_pages: int) -> List[int]:
    """解析页码范围字符串。

    Args:
        page_str: 页码字符串，如 "1-5"、"1,3,5"
        total_pages: 总页数

    Returns:
        页码列表（0-based）
    """
    if not page_str:
        return list(range(total_pages))

    pages = set()
    for part in page_str.split(","):
        part = part.strip()
        if "-" in part:
            start, end = part.split("-", 1)
            start = max(1, int(start.strip()))
            end = min(total_pages, int(end.strip()))
            pages.update(range(start - 1, end))
        else:
            page = int(part)
            if 1 <= page <= total_pages:
                pages.add(page - 1)

    return sorted(pages)


# ============================================================================
# 工具注册
# ============================================================================

def register_file_tools(registry: Any) -> List[str]:
    """注册高级文件处理工具到工具注册表。

    Args:
        registry: 工具注册表

    Returns:
        注册的工具名称列表
    """
    tools = []

    # PDF 读取
    registry.register(
        read_pdf,
        name="read_pdf",
        description="读取 PDF 文件内容，支持指定页码范围。适用于需要提取 PDF 文本的场景。",
        schema={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "PDF 文件路径"},
                "pages": {"type": "string", "description": "页码范围，如 '1-5'、'1,3,5'，不填表示全部"},
            },
            "required": ["file_path"],
        },
    )
    tools.append("read_pdf")

    # PDF 信息
    registry.register(
        get_pdf_info,
        name="get_pdf_info",
        description="获取 PDF 文件信息（页数、标题、作者等）。",
        schema={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "PDF 文件路径"},
            },
            "required": ["file_path"],
        },
    )
    tools.append("get_pdf_info")

    # Excel 读取
    registry.register(
        read_excel,
        name="read_excel",
        description="读取 Excel 文件内容，支持指定工作表。适用于需要处理表格数据的场景。",
        schema={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Excel 文件路径"},
                "sheet_name": {"type": "string", "description": "工作表名称，不填表示第一个工作表"},
                "max_rows": {"type": "integer", "description": "最大读取行数，默认 100", "default": 100},
            },
            "required": ["file_path"],
        },
    )
    tools.append("read_excel")

    # Excel 工作表列表
    registry.register(
        list_excel_sheets,
        name="list_excel_sheets",
        description="列出 Excel 文件中的所有工作表及其大小。",
        schema={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Excel 文件路径"},
            },
            "required": ["file_path"],
        },
    )
    tools.append("list_excel_sheets")

    # Word 读取
    registry.register(
        read_word,
        name="read_word",
        description="读取 Word 文档内容，包括段落和表格。适用于需要处理 Word 文档的场景。",
        schema={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Word 文件路径"},
            },
            "required": ["file_path"],
        },
    )
    tools.append("read_word")

    # 图片 OCR
    registry.register(
        ocr_image,
        name="ocr_image",
        description="对图片进行 OCR 文字识别，支持中英文。适用于需要从图片中提取文字的场景。",
        schema={
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "图片文件路径"},
                "language": {"type": "string", "description": "识别语言：chi_sim=简体中文, eng=英文, chi_sim+eng=中英文混合", "default": "chi_sim+eng"},
            },
            "required": ["file_path"],
        },
    )
    tools.append("ocr_image")

    return tools

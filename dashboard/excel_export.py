"""تقرير Excel احترافي لمرشحي وظيفة — بهوية HireLens الرسمية.

مستقل تمامًا عن الداشبورد: يستقبل بيانات جاهزة ويرجع bytes — لا يتصل بقاعدة
البيانات ولا يقرأ أي أسرار. خمس أوراق: ملخص الوظيفة، المرشحون، تفاصيل
التقييم، التفاصيل الكاملة، README. كل الأوراق RTL وبألوان الهوية.
"""
from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO
from math import ceil

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

# ===== ألوان هوية HireLens (hex بدون #) =====
NAVY = "0F172A"          # Primary Navy
INDIGO = "4F46E5"        # Primary Indigo
BG = "F6F8FB"            # Light Background
CARD = "FFFFFF"          # Card White
LINE = "E2E8F0"          # Border Gray
TEXT2 = "475569"         # Secondary Text
MUTED = "64748B"         # Muted Text
GREEN = "16A34A"
AMBER = "D97706"
RED = "DC2626"
GREEN_SOFT = "ECFDF3"
AMBER_SOFT = "FFF7ED"
RED_SOFT = "FEF2F2"
INDIGO_SOFT = "EEF2FF"
ZEBRA = "F8FAFC"         # الصفوف المتبادلة

FONT_NAME = "Calibri"    # يدعم العربية على كل أجهزة Windows/Office

# ترجمات العرض (نسخة محلية حتى تبقى الوحدة مستقلة عن app.py)
STATUS_AR = {"new": "جديد", "suitable": "مناسب", "needs_review": "بحاجة مراجعة",
             "rejected": "مرفوض", "contacted": "تم التواصل",
             "interview": "مقابلة", "hired": "قبول"}
SPEC_AR = {"accounting": "محاسبة", "sales": "مبيعات", "marketing": "تسويق",
           "it_software": "تقنية - برمجيات", "it_infrastructure": "تقنية - بنية تحتية",
           "hr": "موارد بشرية", "engineering": "هندسة", "operations": "عمليات",
           "customer_service": "خدمة عملاء", "admin": "إدارية", "other": "أخرى"}
JOB_STATUS_AR = {"open": "مفتوحة", "paused": "موقوفة", "closed": "مغلقة"}

DISCLAIMER = "هذا التقرير مساعد لاتخاذ القرار، والقرار النهائي دائمًا لمسؤول التوظيف."
CONFIDENTIAL_NOTICE = "سري — يحتوي بيانات شخصية. لا تشارك هذا الملف إلا مع المخولين."

# محارف بادئة خطيرة في Excel/CSV: صيغ (= + - @) + محارف تحكم تُفسَّر كبداية
# صيغة بعد أن يقتطعها العميل (Tab / CR / LF). OWASP CSV Injection.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")


def safe_excel_value(value):
    """يحيّد Excel/CSV formula injection: نص يبدأ بمحرف صيغة/تحكم يُسبَق بـ ' كنص حرفي.

    يغطي = + - @ إضافةً إلى Tab وCR وLF (محارف بادئة قد تُفسَّر كصيغة).
    القيم غير النصية (أرقام، None) تُرجَع كما هي دون تغيير.
    """
    if isinstance(value, str) and value[:1] in _FORMULA_PREFIXES:
        return "'" + value
    return value


# ===== أدوات تنسيق مختصرة =====
def _fill(color: str) -> PatternFill:
    return PatternFill("solid", fgColor=color)


def _font(size=11, bold=False, color=NAVY, italic=False) -> Font:
    return Font(name=FONT_NAME, size=size, bold=bold, color=color, italic=italic)


def _align(h="right", v="top", wrap=True) -> Alignment:
    # readingOrder=2 → اتجاه النص RTL داخل الخلية
    return Alignment(horizontal=h, vertical=v, wrap_text=wrap,
                     shrink_to_fit=False, readingOrder=2)


_thin = Side(style="thin", color=LINE)
BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)


def _rtl(ws) -> None:
    ws.sheet_view.rightToLeft = True


def _border_range(ws, cell_range: str) -> None:
    """يطبّق الحدود الخفيفة على كامل النطاق، بما فيه الخلايا المدمجة."""
    for row in ws[cell_range]:
        for cell in row:
            cell.border = BORDER


def _display_width(ws, cell) -> float:
    """عرض الخلية التقريبي، مع جمع عروض الأعمدة إذا كانت الخلية مدمجة."""
    for merged in ws.merged_cells.ranges:
        if cell.coordinate in merged:
            return sum(
                float(ws.column_dimensions[get_column_letter(col)].width or 13)
                for col in range(merged.min_col, merged.max_col + 1)
            )
    return float(ws.column_dimensions[get_column_letter(cell.column)].width or 13)


def _wrapped_line_count(value: str, width: float) -> int:
    """تقدير محافظ لعدد الأسطر المرئية في خلية wrapped عربية/مختلطة."""
    chars_per_line = max(8, int(width * 0.9))
    lines = str(value).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return sum(max(1, ceil(len(line) / chars_per_line)) for line in lines)


def _fit_row_height(ws, row: int, min_height: float = 35,
                    max_height: float = 160) -> None:
    """يضبط ارتفاع الصف يدويًا لأن openpyxl لا يدعم AutoFit للنص الملفوف."""
    max_lines = 1
    longest = 0
    for cell in ws[row]:
        if not isinstance(cell.value, str):
            continue
        longest = max(longest, len(cell.value))
        max_lines = max(max_lines, _wrapped_line_count(cell.value, _display_width(ws, cell)))

    height = max(min_height, 8 + max_lines * 18)
    if longest >= 80 or max_lines >= 4:
        height = max(height, 80)
    if longest >= 220 or max_lines >= 7:
        height = max(height, 120)
    if longest >= 400 or max_lines >= 10:
        height = max(height, 160)
    ws.row_dimensions[row].height = min(max_height, height)


def _wrap_all_text_cells(ws) -> None:
    """ضمان أخير: كل خلية نصية wrapped وRTL من دون shrink-to-fit."""
    for row in ws.iter_rows():
        for cell in row:
            if not isinstance(cell.value, str):
                continue
            current = cell.alignment
            cell.alignment = Alignment(
                horizontal=current.horizontal or "right",
                vertical=current.vertical or "top",
                wrap_text=True,
                shrink_to_fit=False,
                readingOrder=2,
            )


def _paint(ws, rows: int, cols: int, color: str = BG) -> None:
    """خلفية عامة للورقة (Excel لا يدعم خلفية ورقة — نلوّن نطاقًا كافيًا)."""
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            ws.cell(row=r, column=c).fill = _fill(color)


def _level(score: float, hard_failed: bool) -> tuple[str, str, str]:
    """(النص, لون النص, لون الخلفية) حسب مستوى المطابقة."""
    if hard_failed or score < 50:
        return "غير مناسب", RED, RED_SOFT
    if score >= 75:
        return "مطابقة قوية", GREEN, GREEN_SOFT
    return "يحتاج مراجعة", AMBER, AMBER_SOFT


def _join(values, sep="؛ ", limit=5) -> str:
    vals = [str(v) for v in (values or []) if v]
    return sep.join(vals[:limit])


def _join_preview(values, sep="؛ ", limit=5) -> str:
    """أول عناصر القائمة للشيت الرئيسي مع إشارة آمنة إلى بقية التفاصيل."""
    vals = [str(v) for v in (values or []) if v]
    preview = sep.join(vals[:limit])
    extra = len(vals) - limit
    if extra > 0:
        suffix = f"+ عدد {extra} عناصر إضافية في شيت «التفاصيل الكاملة»"
        return f"{preview}\n{suffix}" if preview else suffix
    return preview


def _join_all(values) -> str:
    """جميع عناصر القائمة دون حد، مع عنصر واحد في كل سطر لسهولة القراءة."""
    return "\n".join(str(v) for v in (values or []) if v)


def report_filename(job: dict) -> str:
    """HireLens_Candidates_Report_<job_title>_<YYYY-MM-DD>.xlsx — آمن لأسماء Windows."""
    title = str(job.get("job_title") or "وظيفة").strip()
    safe = re.sub(r"_+", "_", re.sub(r"[^\w\-]", "_", title)).strip("_") or "وظيفة"
    return f"HireLens_Candidates_Report_{safe}_{datetime.now():%Y-%m-%d}.xlsx"


# =====================================================================
# Sheet 1: ملخص الوظيفة
# =====================================================================
def _sheet_summary(wb: Workbook, job: dict, matches: list[dict]) -> None:
    ws = wb.active
    ws.title = "ملخص الوظيفة"
    _rtl(ws)
    _paint(ws, rows=26, cols=8)
    for c, w in zip("ABCDEFGH", (3, 16, 16, 16, 16, 16, 16, 3)):
        ws.column_dimensions[c].width = w

    scores = [float(m.get("total_score") or 0) for m in matches]
    strong = sum(1 for m in matches
                 if float(m.get("total_score") or 0) >= 75 and not m.get("hard_filter_failed"))
    avg_score = (sum(scores) / len(scores)) if scores else 0.0
    top_score = max(scores) if scores else 0.0

    # --- الترويسة ---
    ws.merge_cells("B2:G2")
    h = ws["B2"]
    h.value = "HireLens"
    h.font = _font(22, bold=True, color=CARD)
    h.alignment = _align(h="center", v="center")
    ws.merge_cells("B3:G3")
    s = ws["B3"]
    s.value = "تقرير مطابقة المرشحين"
    s.font = _font(13, color=INDIGO_SOFT)
    s.alignment = _align(h="center", v="center")
    for row in (2, 3):
        for c in range(2, 8):
            ws.cell(row=row, column=c).fill = _fill(NAVY)
    _border_range(ws, "B2:G2")
    _border_range(ws, "B3:G3")
    ws.row_dimensions[2].height = 40
    ws.row_dimensions[3].height = 35

    # --- بيانات الوظيفة ---
    info = [
        ("اسم الوظيفة", str(job.get("job_title") or "-")),
        ("حالة الوظيفة", JOB_STATUS_AR.get(job.get("status"), job.get("status") or "-")),
        ("المدينة", str(job.get("location") or "-")),
        ("التخصص", SPEC_AR.get(job.get("required_specialization"),
                                job.get("required_specialization") or "-")),
        ("تاريخ التصدير", f"{datetime.now():%Y-%m-%d %H:%M}"),
    ]
    r = 5
    for label, value in info:
        lc = ws.cell(row=r, column=2, value=label)
        lc.font = _font(11, bold=True, color=MUTED)
        lc.alignment = _align()
        lc.fill = _fill(CARD)
        lc.border = BORDER
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=7)
        vc = ws.cell(row=r, column=3, value=safe_excel_value(value))
        vc.font = _font(11, color=NAVY)
        vc.alignment = _align()
        for c in range(3, 8):
            cell = ws.cell(row=r, column=c)
            cell.fill = _fill(CARD)
            cell.border = BORDER
        _fit_row_height(ws, r)
        r += 1

    # --- بطاقات KPI (مثل الداشبورد) ---
    kpis = [
        ("عدد المرشحين", len(matches), NAVY),
        ("مرشحون أقوياء (75 فأعلى)", strong, GREEN),
        ("متوسط نسبة المطابقة", f"{avg_score:.0f}%", INDIGO),
        ("أعلى نسبة مطابقة", f"{top_score:.0f}%", INDIGO),
    ]
    kr = r + 1
    for i, (label, value, color) in enumerate(kpis):
        col = 2 + i  # B..E — أعمدة متجاورة تظهر كبطاقات
        lc = ws.cell(row=kr, column=col, value=label)
        lc.font = _font(10, bold=True, color=MUTED)
        lc.alignment = _align(h="center", v="center")
        lc.fill = _fill(CARD)
        lc.border = BORDER
        vc = ws.cell(row=kr + 1, column=col, value=safe_excel_value(value))
        vc.font = _font(16, bold=True, color=color)
        vc.alignment = _align(h="center", v="center")
        vc.fill = _fill(CARD)
        vc.border = BORDER
    ws.row_dimensions[kr].height = 38
    ws.row_dimensions[kr + 1].height = 35

    # --- الملاحظة ---
    nr = kr + 3
    ws.merge_cells(start_row=nr, start_column=2, end_row=nr, end_column=7)
    note = ws.cell(row=nr, column=2, value=DISCLAIMER)
    note.font = _font(10, italic=True, color=MUTED)
    note.alignment = _align()
    _border_range(ws, f"B{nr}:G{nr}")
    _fit_row_height(ws, nr)

    nr2 = nr + 1
    ws.merge_cells(start_row=nr2, start_column=2, end_row=nr2, end_column=7)
    conf = ws.cell(row=nr2, column=2, value=CONFIDENTIAL_NOTICE)
    conf.font = _font(10, bold=True, color=RED)
    conf.alignment = _align()
    _border_range(ws, f"B{nr2}:G{nr2}")
    _fit_row_height(ws, nr2)


# =====================================================================
# Sheet 2: المرشحون (الجدول الرئيسي)
# =====================================================================
CAND_COLUMNS = [
    ("الترتيب", 7), ("اسم المرشح", 24), ("المسمى الحالي", 20), ("التخصص", 15),
    ("المدينة", 12), ("الجنسية", 12), ("سنوات الخبرة", 12), ("البريد الإلكتروني", 26),
    ("رقم الجوال", 16), ("نسبة المطابقة", 13), ("مستوى المطابقة", 15),
    ("حالة المرشح", 13), ("أهم أسباب الترشيح", 58), ("نقاط القوة", 62),
    ("المعلومات الناقصة", 62), ("اسم ملف السيرة", 30), ("تاريخ الإضافة", 13),
]


def _sheet_candidates(wb: Workbook, matches: list[dict]) -> None:
    ws = wb.create_sheet("المرشحون")
    _rtl(ws)

    # صف العناوين
    for i, (title, width) in enumerate(CAND_COLUMNS, start=1):
        cell = ws.cell(row=1, column=i, value=title)
        cell.font = _font(11, bold=True, color=CARD)
        cell.fill = _fill(NAVY)
        cell.alignment = _align(h="center", v="center")
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 38

    for rank, m in enumerate(matches, start=1):
        cand = m.get("candidates") or {}
        score = float(m.get("total_score") or 0)
        hard = bool(m.get("hard_filter_failed"))
        level_txt, level_color, level_soft = _level(score, hard)
        row = rank + 1
        values = [
            rank,
            cand.get("full_name") or "-",
            cand.get("job_title") or "-",
            SPEC_AR.get(cand.get("specialization"), cand.get("specialization") or "-"),
            cand.get("city") or "-",
            cand.get("nationality") or "-",
            cand.get("years_of_experience"),
            cand.get("email") or "-",
            cand.get("phone") or "-",
            score / 100.0,                       # تُعرض 85% عبر number_format
            level_txt,
            STATUS_AR.get(cand.get("current_status"), cand.get("current_status") or "-"),
            _join_preview(m.get("match_reasons")),
            _join_preview(cand.get("strengths")),
            _join_preview(cand.get("missing_information")),
            cand.get("resume_file_name") or "-",
            str(cand.get("first_seen_at") or "")[:10] or "-",
        ]
        zebra = _fill(ZEBRA) if rank % 2 == 0 else _fill(CARD)
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=row, column=c, value=safe_excel_value(v))
            cell.font = _font(11, color=TEXT2)
            cell.alignment = _align()
            cell.border = BORDER
            cell.fill = zebra
        # تلوين نسبة المطابقة ومستواها حسب المستوى
        pc = ws.cell(row=row, column=10)
        pc.number_format = "0%"
        pc.font = _font(11, bold=True, color=level_color)
        pc.fill = _fill(level_soft)
        pc.alignment = _align(h="center")
        lc = ws.cell(row=row, column=11)
        lc.font = _font(11, bold=True, color=level_color)
        lc.fill = _fill(level_soft)
        lc.alignment = _align(h="center")
        # الترتيب في المنتصف
        ws.cell(row=row, column=1).alignment = _align(h="center")
        _fit_row_height(ws, row)

    last_col = get_column_letter(len(CAND_COLUMNS))
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{last_col}{ws.max_row}"


# =====================================================================
# Sheet 3: تفاصيل التقييم (score breakdown)
# =====================================================================
BREAKDOWN_KEYS = [
    ("skills", "المهارات"), ("experience", "الخبرة"), ("specialization", "التخصص"),
    ("certifications", "الشهادات"), ("location", "الموقع"), ("languages", "اللغة"),
    ("extras", "نقاط إضافية"),
]


def _sheet_breakdown(wb: Workbook, job: dict, matches: list[dict]) -> None:
    ws = wb.create_sheet("تفاصيل التقييم")
    _rtl(ws)
    headers = (["اسم المرشح", "الوظيفة"] + [ar for _, ar in BREAKDOWN_KEYS]
               + ["الدرجة النهائية", "سبب القرار"])
    widths = [24, 20] + [12] * len(BREAKDOWN_KEYS) + [13, 65]
    for i, (title, width) in enumerate(zip(headers, widths), start=1):
        cell = ws.cell(row=1, column=i, value=title)
        cell.font = _font(11, bold=True, color=CARD)
        cell.fill = _fill(NAVY)
        cell.alignment = _align(h="center", v="center")
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 38

    job_title = str(job.get("job_title") or "-")
    for rank, m in enumerate(matches, start=1):
        cand = m.get("candidates") or {}
        score = float(m.get("total_score") or 0)
        hard = bool(m.get("hard_filter_failed"))
        _, level_color, level_soft = _level(score, hard)
        breakdown = m.get("score_breakdown") or {}
        row = rank + 1
        values = [cand.get("full_name") or "-", job_title]
        for key, _ar in BREAKDOWN_KEYS:
            part = breakdown.get(key) if isinstance(breakdown, dict) else None
            if isinstance(part, dict) and "points" in part:
                values.append(f"{part.get('points', 0):g} من {part.get('max', 0):g}")
            else:
                values.append("-")   # breakdown غير موجود → لا نكسر التصدير
        values.append(score / 100.0)
        values.append(str(m.get("explanation_ar") or _join(m.get("match_reasons")) or "-"))

        zebra = _fill(ZEBRA) if rank % 2 == 0 else _fill(CARD)
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row=row, column=c, value=safe_excel_value(v))
            cell.font = _font(11, color=TEXT2)
            cell.alignment = _align(h="center" if 2 < c < len(values) else "right")
            cell.border = BORDER
            cell.fill = zebra
        fc = ws.cell(row=row, column=len(values) - 1)
        fc.number_format = "0%"
        fc.font = _font(11, bold=True, color=level_color)
        fc.fill = _fill(level_soft)
        _fit_row_height(ws, row)

    last_col = get_column_letter(len(headers))
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{last_col}{ws.max_row}"


# =====================================================================
# Sheet 4: التفاصيل الكاملة
# =====================================================================
FULL_DETAIL_COLUMNS = [
    ("الترتيب", 7), ("اسم المرشح", 24), ("الوظيفة", 22),
    ("أسباب المطابقة", 65), ("نقاط القوة", 65),
    ("المعلومات الناقصة", 65), ("الملاحظات", 70),
]


def _sheet_full_details(wb: Workbook, job: dict, matches: list[dict]) -> None:
    ws = wb.create_sheet("التفاصيل الكاملة")
    _rtl(ws)

    for i, (title, width) in enumerate(FULL_DETAIL_COLUMNS, start=1):
        cell = ws.cell(row=1, column=i, value=title)
        cell.font = _font(11, bold=True, color=CARD)
        cell.fill = _fill(NAVY)
        cell.alignment = _align(h="center", v="center")
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 38

    job_title = str(job.get("job_title") or "-")
    for rank, m in enumerate(matches, start=1):
        cand = m.get("candidates") or {}
        row = rank + 1
        values = [
            rank,
            cand.get("full_name") or "-",
            job_title,
            _join_all(m.get("match_reasons")) or "-",
            _join_all(cand.get("strengths")) or "-",
            _join_all(cand.get("missing_information")) or "-",
            str(m.get("explanation_ar") or "-"),
        ]
        zebra = _fill(ZEBRA) if rank % 2 == 0 else _fill(CARD)
        for c, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=c, value=safe_excel_value(value))
            cell.font = _font(11, color=TEXT2)
            cell.alignment = _align()
            cell.border = BORDER
            cell.fill = zebra
        ws.cell(row=row, column=1).alignment = _align(h="center")
        _fit_row_height(ws, row, max_height=409)

    last_col = get_column_letter(len(FULL_DETAIL_COLUMNS))
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{last_col}{ws.max_row}"


# =====================================================================
# Sheet 5: README
# =====================================================================
def _sheet_readme(wb: Workbook) -> None:
    ws = wb.create_sheet("README")
    _rtl(ws)
    _paint(ws, rows=22, cols=8)
    ws.column_dimensions["A"].width = 3
    for c in "BCDEFG":
        ws.column_dimensions[c].width = 17

    ws.merge_cells("B2:G2")
    t = ws["B2"]
    t.value = "دليل قراءة التقرير — HireLens"
    t.font = _font(15, bold=True, color=CARD)
    t.alignment = _align(h="center", v="center")
    for c in range(2, 8):
        ws.cell(row=2, column=c).fill = _fill(NAVY)
    _border_range(ws, "B2:G2")
    ws.row_dimensions[2].height = 35

    lines = [
        ("نسبة المطابقة", "درجة من 100 تُحسب بمعادلة معلنة: المهارات 30% · الخبرة 20% · "
                          "التخصص 15% · الشهادات 10% · الموقع 10% · اللغة 10% · عوامل إضافية 5%."),
        ("مطابقة قوية", "75% فأعلى — يُنصح بالتواصل مع المرشح مبكرًا."),
        ("يحتاج مراجعة", "من 50% إلى 74% — راجع السيرة الأصلية قبل القرار."),
        ("غير مناسب", "أقل من 50% أو لم يحقق شرطًا إلزاميًا للوظيفة."),
        ("تنبيه", "التحليل والترشيح آليان بمساعدة الذكاء الاصطناعي، وهما أداة مساعدة "
                  "فقط — القرار النهائي دائمًا لمسؤول التوظيف."),
        ("النظام", "HireLens — فرز السير الذاتية بذكاء."),
        ("تاريخ إنشاء التقرير", f"{datetime.now():%Y-%m-%d %H:%M}"),
    ]
    r = 4
    for label, text in lines:
        lc = ws.cell(row=r, column=2, value=label)
        lc.font = _font(11, bold=True, color=INDIGO)
        lc.alignment = _align(v="top")
        lc.fill = _fill(CARD)
        lc.border = BORDER
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=7)
        vc = ws.cell(row=r, column=3, value=text)
        vc.font = _font(11, color=TEXT2)
        vc.alignment = _align(v="top", wrap=True)
        for c in range(3, 8):
            ws.cell(row=r, column=c).fill = _fill(CARD)
            ws.cell(row=r, column=c).border = BORDER
        _fit_row_height(ws, r)
        r += 1


# =====================================================================
# نقطة الدخول
# =====================================================================
def create_candidates_excel_report(job: dict, candidates: list[dict],
                                   matches: list[dict]) -> bytes:
    """ينشئ تقرير Excel كاملًا (5 أوراق RTL بهوية HireLens) ويرجعه bytes.

    job: صف الوظيفة · candidates: صفوف المرشحين (مرجعية) ·
    matches: صفوف candidate_job_matches مع candidates متداخلة —
    تُرتَّب تنازليًا حسب النسبة داخل الدالة.
    """
    matches = sorted(matches or [],
                     key=lambda m: float(m.get("total_score") or 0), reverse=True)
    wb = Workbook()
    _sheet_summary(wb, job or {}, matches)
    _sheet_candidates(wb, matches)
    _sheet_breakdown(wb, job or {}, matches)
    _sheet_full_details(wb, job or {}, matches)
    _sheet_readme(wb)
    for ws in wb.worksheets:
        _wrap_all_text_cells(ws)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

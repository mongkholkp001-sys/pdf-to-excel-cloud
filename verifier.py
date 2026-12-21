"""
verifier.py - ระบบตรวจสอบความถูกต้อง (PDF <-> Excel) และจัดเรียงไฟล์ PDF ตามลำดับใน Excel
รองรับทั้งเอกสาร ท.ร.14/1 (แบบรับรอง / ไม่รับรอง) และรายงานสืบทรัพย์กรมที่ดิน (25 คอลัมน์)
"""

import os
import re
import gc
import difflib
from concurrent.futures import ThreadPoolExecutor, as_completed

import fitz  # PyMuPDF
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from PIL import Image

import extractor
import land_extractor


def _digits_only(val):
    if val is None:
        return ''
    return re.sub(r'\D', '', str(val).translate(extractor.THAI_DIGIT_TRANS))


def _norm_name_for_match(name):
    """Normalizes a Thai person name for robust PDF <-> Excel matching (strips title, spaces, OCR tone diffs)."""
    if not name:
        return ''
    s = extractor.clean_thai_text(str(name))
    # Strip leading known titles
    s = re.sub(r'^(?:ชื่อ|ชือ|ซื้อ|ซื่อ)\s*', '', s).strip()
    for t in extractor.KNOWN_TITLES:
        if s.startswith(t):
            s = s[len(t):].strip()
            break
    s = re.sub(r'[^ก-๙]', '', s)
    return s


def _exact_thai_name_cmp(name):
    """Normalizes only whitespace/title spacing while PRESERVING every Thai vowel and tone mark for strict comparison."""
    if not name:
        return ''
    s = str(name).strip()
    s = s.replace('\u0e4d\u0e32', '\u0e33').replace('ํา', 'ำ')
    s = re.sub(r'\s+', '', s)
    return s


def _has_leading_combining_mark(text):
    if not text:
        return False
    for tok in re.split(r'[\s\.]+', str(text)):
        if tok and re.match(r'^[\u0e31\u0e34-\u0e3a\u0e47-\u0e4e]', tok):
            return True
    return False


def _name_similarity(a, b):
    na = _norm_name_for_match(a)
    nb = _norm_name_for_match(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sa = extractor._thai_ocr_skeleton(na)
    sb = extractor._thai_ocr_skeleton(nb)
    if sa == sb:
        return 0.96
    return max(
        difflib.SequenceMatcher(None, na, nb).ratio(),
        difflib.SequenceMatcher(None, sa, sb).ratio() * 0.96,
    )


def _norm_deed(val):
    if not val:
        return ''
    s = str(val).strip()
    if s in ('-', 'ไม่พบทรัพย์', 'ไม่มี'):
        return ''
    return re.sub(r'[^0-9/\-]', '', s)


def _find_col(headers, keywords, exclude=()):
    """Finds 0-based column index matching any keyword (and not containing excluded substrings)."""
    for kw in keywords:
        for idx, h in enumerate(headers):
            hs = str(h or '').strip()
            if not hs:
                continue
            if any(ex in hs for ex in exclude):
                continue
            if kw in hs:
                return idx
    return None


def read_excel_records(excel_path, doc_type='auto'):
    """
    Reads rows from an Excel file (.xlsx) and auto-detects whether it is Civil Reg ('civil') or Land ('land').
    Returns (detected_type, rows_list, raw_headers).
    """
    wb = openpyxl.load_workbook(excel_path, data_only=True)
    # Prefer standard sheet if present
    if 'ข้อมูลแบบมาตรฐาน' in wb.sheetnames:
        ws = wb['ข้อมูลแบบมาตรฐาน']
    else:
        ws = wb.active

    all_rows = list(ws.iter_rows(values_only=True))
    wb.close()

    if not all_rows:
        return (doc_type if doc_type != 'auto' else 'civil'), [], []

    # Find header row (first non-empty row within top 5 rows)
    hdr_idx = 0
    for i in range(min(5, len(all_rows))):
        non_empty = [c for c in all_rows[i] if c is not None and str(c).strip() != '']
        if len(non_empty) >= 2:
            hdr_idx = i
            break

    headers = [str(c or '').strip() for c in all_rows[hdr_idx]]
    hdr_joined = ' '.join(headers)

    if doc_type == 'auto':
        if any(k in hdr_joined for k in ('เลขที่โฉนด', 'ผลการสืบทรัพย์', 'หน้าสำรวจ', 'เลขที่ดิน', 'สำนักงานที่ดิน', 'หลักประกัน')):
            detected = 'land'
        elif any(k in hdr_joined for k in ('รหัสประจำบ้าน', 'มารดา', 'บิดา', 'ที่อยู่ตามทะเบียนบ้าน', 'สำนักทะเบียน')):
            detected = 'civil'
        else:
            detected = 'civil'
    else:
        detected = 'land' if doc_type == 'land' else 'civil'

    # Map column indices cleanly
    c_no = _find_col(headers, ['ลำดับ', 'ที่', 'No'])
    c_cid = _find_col(headers, ['เลขประจำตัวประชาชน', 'เลขบัตรประชาชน', 'เลขประจำตัว', 'CID', 'ID'], exclude=('มารดา', 'บิดา'))
    c_hid = _find_col(headers, ['รหัสประจำบ้าน', 'เลขรหัสประจำบ้าน'])
    c_name = _find_col(headers, ['ชื่อ-นามสกุล', 'ชื่อ - นามสกุล', 'รายชื่อ', 'ชื่อผู้ถือกรรมสิทธิ์', 'ชื่อตัว', 'ชื่อ'], exclude=('มารดา', 'บิดา'))
    c_title = _find_col(headers, ['คำนำหน้า'])
    c_lname = _find_col(headers, ['นามสกุล'])
    c_gender = _find_col(headers, ['เพศ'])
    c_dob = _find_col(headers, ['วันเดือนปีเกิด', 'วันเกิด', 'เกิดเมื่อ'])
    c_age = _find_col(headers, ['อายุ'])
    c_status = _find_col(headers, ['สถานภาพ'])
    c_mname = _find_col(headers, ['มารดา'], exclude=('เลขบัตร', 'สัญชาติ'))
    c_mcid = _find_col(headers, ['เลขบัตรมารดา', 'เลขประจำตัวมารดา'])
    c_fname = _find_col(headers, ['บิดา'], exclude=('เลขบัตร', 'สัญชาติ'))
    c_fcid = _find_col(headers, ['เลขบัตรบิดา', 'เลขประจำตัวบิดา'])
    c_addr = _find_col(headers, ['ที่อยู่ตามทะเบียนบ้าน', 'ที่อยู่'])
    c_reg = _find_col(headers, ['สำนักทะเบียน'], exclude=('ที่ออก',))
    c_move = _find_col(headers, ['วันที่แจ้ง/ย้ายเข้า', 'ย้ายเข้า'])
    c_print = _find_col(headers, ['วันที่พิมพ์', 'พิมพ์เมื่อ'])
    c_remark = _find_col(headers, ['บันทึกเพิ่มเติม', 'หมายเหตุ'])

    # Land-specific columns
    c_search = _find_col(headers, ['ผลการสืบทรัพย์'])
    c_asset = _find_col(headers, ['ประเภทหลักประกัน'])
    c_deed = _find_col(headers, ['เลขที่โฉนด', 'เลขโฉนด'])
    c_survey = _find_col(headers, ['หน้าสำรวจ'])
    c_landno = _find_col(headers, ['เลขที่ดิน'])
    c_tambon = _find_col(headers, ['ตำบล/แขวง', 'ตำบล', 'แขวง'])
    c_amphoe = _find_col(headers, ['อำเภอ/เขต', 'อำเภอ', 'เขต'])
    c_prov = _find_col(headers, ['จังหวัด'])
    c_area = _find_col(headers, ['เนื้อที่'])
    c_office = _find_col(headers, ['สำนักงานที่ดิน'])

    def _cell(row, col_i):
        if col_i is None or col_i >= len(row):
            return ''
        v = row[col_i]
        return '' if v is None else str(v).strip()

    records = []
    seq_auto = 0
    for r_idx in range(hdr_idx + 1, len(all_rows)):
        row = all_rows[r_idx]
        if not any(v is not None and str(v).strip() != '' for v in row):
            continue
        seq_auto += 1
        raw_no = _cell(row, c_no)
        full_name = _cell(row, c_name)
        if c_lname is not None and c_name is not None and c_lname != c_name:
            t_p = _cell(row, c_title)
            ln_p = _cell(row, c_lname)
            if ln_p and ln_p not in full_name:
                full_name = f"{t_p}{full_name} {ln_p}".strip()

        cid_raw = _cell(row, c_cid)
        cid_d = _digits_only(cid_raw)
        rec = {
            'seq': raw_no or str(seq_auto),
            'excel_row': r_idx + 1,  # 1-based Excel row number
            'cid': cid_raw,
            'cid_digits': cid_d,
            'hid': _cell(row, c_hid),
            'full_name': full_name,
            'gender': _cell(row, c_gender),
            'dob': _cell(row, c_dob),
            'age': _cell(row, c_age),
            'status': _cell(row, c_status),
            'mother_name': _cell(row, c_mname),
            'mother_cid': _cell(row, c_mcid),
            'father_name': _cell(row, c_fname),
            'father_cid': _cell(row, c_fcid),
            'address': _cell(row, c_addr),
            'reg_office': _cell(row, c_reg),
            'move_date': _cell(row, c_move),
            'print_date': _cell(row, c_print),
            'person_status': _cell(row, c_remark),
            # Land fields
            'search_result': _cell(row, c_search),
            'asset_type': _cell(row, c_asset),
            'deed_no': _cell(row, c_deed),
            'survey_page': _cell(row, c_survey),
            'land_no': _cell(row, c_landno),
            'tambon': _cell(row, c_tambon),
            'amphoe': _cell(row, c_amphoe),
            'province': _cell(row, c_prov),
            'area_text': _cell(row, c_area),
            'land_office': _cell(row, c_office),
        }
        records.append(rec)

    return detected, records, headers


def _extract_civil_pages_with_meta(pdf_paths, orig_names_map=None, progress_callback=None):
    """Extracts all Civil Reg pages across pdf_paths while recording source_file and source_page."""
    if isinstance(pdf_paths, str):
        pdf_paths = [pdf_paths]

    page_counts = []
    for p in pdf_paths:
        d = fitz.open(p)
        page_counts.append(len(d))
        d.close()
    total_all = max(sum(page_counts), 1)
    done_before = 0
    all_recs = []

    for f_idx, p_path in enumerate(pdf_paths):
        fname = (orig_names_map or {}).get(p_path) or os.path.basename(p_path)
        base_d = done_before

        def _cb(cur, tot, _b=base_d):
            if progress_callback:
                progress_callback(_b + cur, total_all)

        recs = extractor.extract_pdf_data(p_path, progress_callback=_cb, doc_type='uncertified')
        # Keep page order metadata
        for r_i, r in enumerate(recs, start=1):
            r['_source_file'] = fname
            r['_source_page'] = r.get('no', r_i)
            r['_cid_digits'] = _digits_only(r.get('cid'))
            all_recs.append(r)
        done_before += page_counts[f_idx]

    return all_recs


def _export_verification_report_xlsx(report_data, output_path):
    """Exports a formatted Excel verification report listing every issue & missing PDF item."""
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = 'รายการที่พบข้อผิดพลาด'

    header_fill = PatternFill(start_color='1F4E79', end_color='1F4E79', fill_type='solid')
    header_font = Font(name='Segoe UI', size=11, bold=True, color='FFFFFF')
    data_font = Font(name='Segoe UI', size=10)
    err_fill = PatternFill(start_color='FEE2E2', end_color='FEE2E2', fill_type='solid')
    warn_fill = PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid')
    thin = Side(border_style='thin', color='D9D9D9')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    headers = [
        'ลำดับปัญหา', 'ระดับ', 'ลำดับใน Excel', 'แถว Excel', 'หน้า PDF',
        'เลขบัตรประชาชน', 'ชื่อ-นามสกุล', 'ช่องข้อมูลที่ตรวจพบ',
        'ค่าเดิมใน Excel', 'ค่าที่ตรวจพบจาก PDF / คำแนะนำ', 'รายละเอียดข้อผิดพลาด'
    ]
    ws1.append(headers)
    for cell in ws1[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
    ws1.row_dimensions[1].height = 28

    for idx, iss in enumerate(report_data.get('issues', []), start=1):
        sev_label = 'ผิดพลาด (ต้องแก้)' if iss.get('severity') == 'error' else 'แจ้งเตือน (ควรตรวจ)'
        ws1.append([
            idx,
            sev_label,
            iss.get('excel_seq', '-'),
            iss.get('excel_row', '-'),
            iss.get('pdf_page', '-'),
            iss.get('cid', '-'),
            iss.get('name', '-'),
            iss.get('field', '-'),
            iss.get('excel_val', '-'),
            iss.get('pdf_val', '-'),
            iss.get('message', '')
        ])
        r_num = ws1.max_row
        ws1.row_dimensions[r_num].height = 22
        row_fill = err_fill if iss.get('severity') == 'error' else warn_fill
        for c in ws1[r_num]:
            c.font = data_font
            c.border = border
            c.fill = row_fill
            c.alignment = Alignment(horizontal='center' if c.column in (1, 2, 3, 4, 5) else 'left', vertical='center', wrap_text=True)

    # Sheet 2: Summary
    ws2 = wb.create_sheet(title='สรุปผลการตรวจสอบ')
    summary = report_data.get('summary', {})
    ws2.append(['รายการสรุป', 'จำนวน / ผลลัพธ์'])
    for c in ws2[1]:
        c.fill = header_fill
        c.font = header_font
    summary_rows = [
        ('ประเภทเอกสาร', 'ท.ร.14/1 (ทะเบียนราษฎร)' if report_data.get('doc_type') == 'civil' else 'กรรมสิทธิ์ที่ดิน (กรมที่ดิน)'),
        ('จำนวนแถวข้อมูลใน Excel', summary.get('excel_rows', 0)),
        ('จำนวนรายการที่อ่านได้จาก PDF', summary.get('pdf_records', 0)),
        ('จับคู่ตรงกับ PDF สำเร็จ', summary.get('matched_rows', 0)),
        ('แถวที่ผ่านครบถ้วน 100%', summary.get('clean_rows', 0)),
        ('แถวที่พบข้อผิดพลาด / ต้องแก้ไข', summary.get('rows_with_issues', 0)),
        ('จำนวนจุดผิดพลาดร้ายแรง (Error)', summary.get('error_count', 0)),
        ('จำนวนจุดแจ้งเตือน (Warning)', summary.get('warning_count', 0)),
        ('มีใน PDF แต่ตกหล่นจาก Excel', summary.get('missing_in_excel_count', 0)),
        ('มีใน Excel แต่ไม่พบใน PDF', summary.get('missing_in_pdf_count', 0)),
    ]
    for k, v in summary_rows:
        ws2.append([k, v])

    for ws in (ws1, ws2):
        for col in ws.columns:
            col_l = get_column_letter(col[0].column)
            max_len = max(len(str(c.value or '')) for c in col)
            ws.column_dimensions[col_l].width = min(max(max_len * 1.45, 14), 52)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb.save(output_path)
    return output_path


def verify_excel_against_pdf(pdf_paths, excel_path, doc_type='auto', orig_names_map=None, progress_callback=None, report_xlsx_path=None):
    """
    Mode 1: Verifies an Excel file against source PDF(s) for both Civil Reg (ท.ร.14/1) and Land (กรรมสิทธิ์ที่ดิน).
    Checks completeness, Mod-11 CID/HID checksums, parent fields, DOPA 7,436-subdistrict geography,
    age consistency, and cross-checks values directly against the PDF pages.
    """
    detected_type, excel_rows, _ = read_excel_records(excel_path, doc_type=doc_type)

    if progress_callback:
        progress_callback(10, 100, f'อ่านไฟล์ Excel สำเร็จ ({len(excel_rows)} รายการ) กำลังอ่านไฟล์ PDF ต้นฉบับเพื่อเทียบข้อมูล...')

    if detected_type == 'land':
        def _lcb(cur, tot):
            if progress_callback:
                pct = 12 + int((cur / max(tot, 1)) * 73)
                progress_callback(pct, 100, f'กำลังอ่านหน้าเอกสารที่ดินจาก PDF หน้าที่ {cur}/{tot} ({pct}%)...')
        pdf_records = land_extractor.extract_land_pdf_to_records(pdf_paths, progress_callback=_lcb)
    else:
        def _ccb(cur, tot):
            if progress_callback:
                pct = 12 + int((cur / max(tot, 1)) * 73)
                progress_callback(pct, 100, f'กำลังอ่านเอกสาร ท.ร.14/1 จาก PDF หน้าที่ {cur}/{tot} ({pct}%)...')
        pdf_records = _extract_civil_pages_with_meta(pdf_paths, orig_names_map=orig_names_map, progress_callback=_ccb)

    if progress_callback:
        progress_callback(88, 100, 'กำลังเปรียบเทียบข้อมูล Excel กับ PDF และตรวจสอบฐานข้อมูลกรมการปกครอง...')

    issues = []
    rows_with_issues = set()
    dopa_tree = extractor._load_thai_locations()

    def _add_issue(severity, excel_seq, excel_row, pdf_page, cid, name, field, excel_val, pdf_val, message):
        issues.append({
            'severity': severity,
            'excel_seq': str(excel_seq or '-'),
            'excel_row': excel_row if excel_row is not None else '-',
            'pdf_page': str(pdf_page or '-'),
            'cid': cid or '-',
            'name': name or '-',
            'field': field,
            'excel_val': str(excel_val if excel_val not in (None, '') else '(ว่าง)'),
            'pdf_val': str(pdf_val if pdf_val not in (None, '') else '-'),
            'message': message,
        })
        if excel_row not in (None, '-'):
            rows_with_issues.add(excel_row)

    matched_rows = 0
    missing_in_pdf_count = 0
    missing_in_excel_count = 0

    if detected_type == 'civil':
        # Index PDF records by CID digits and list for fuzzy name fallback
        pdf_by_cid = {}
        for idx_p, pr in enumerate(pdf_records):
            cd = _digits_only(pr.get('cid'))
            if cd:
                pdf_by_cid.setdefault(cd, []).append((idx_p, pr))

        used_pdf_indices = set()
        seen_excel_cids = {}
        bad_labels = ('ชื่อ', 'ชชื่อ', 'ขชื่อ', 'ชซื้อ', 'ชซีอ', 'ชีอ', 'ชีือ', 'ขีือ', 'ขีอ', 'ซีือ', 'ซีอ', 'ซื้อ', 'เพศ', 'มารดาชื่อ', 'บิดาชื่อ', 'มารดา', 'บิดา')

        for er in excel_rows:
            seq = er['seq']
            erow = er['excel_row']
            cid = er['cid']
            cd = er['cid_digits']
            name = er['full_name']

            # Duplicate CID check in Excel
            if cd and len(cd) == 13:
                if cd in seen_excel_cids:
                    _add_issue('warning', seq, erow, '-', cid, name, 'เลขประจำตัวประชาชน', cid, f'ซ้ำกับลำดับ {seen_excel_cids[cd]}', f'พบเลขบัตรประชาชนซ้ำในไฟล์ Excel (ซ้ำกับลำดับที่ {seen_excel_cids[cd]})')
                else:
                    seen_excel_cids[cd] = seq

            # 1. Match Excel row to PDF record
            matched_pdf = None
            matched_p_idx = None
            if cd and cd in pdf_by_cid:
                for p_i, pr in pdf_by_cid[cd]:
                    if p_i not in used_pdf_indices:
                        matched_pdf = pr
                        matched_p_idx = p_i
                        break
                if matched_pdf is None:
                    matched_p_idx, matched_pdf = pdf_by_cid[cd][0]
            if matched_pdf is None and name:
                best_sim = 0.0
                for p_i, pr in enumerate(pdf_records):
                    if p_i in used_pdf_indices:
                        continue
                    sim = _name_similarity(name, pr.get('full_name', ''))
                    if sim > best_sim:
                        best_sim = sim
                        matched_p_idx, matched_pdf = p_i, pr
                if best_sim < 0.78:
                    matched_pdf, matched_p_idx = None, None

            pdf_pg_lbl = '-'
            if matched_pdf is not None:
                used_pdf_indices.add(matched_p_idx)
                matched_rows += 1
                pdf_pg_lbl = f"หน้า {matched_pdf.get('_source_page', matched_p_idx + 1)}"
            else:
                missing_in_pdf_count += 1
                _add_issue('error', seq, erow, '-', cid, name, 'ไม่พบใน PDF', f'{cid} / {name}', 'ไม่พบ', 'มีรายชื่อนี้ในไฟล์ Excel แต่ไม่พบหน้าเอกสารที่ตรงกันในไฟล์ PDF ต้นฉบับ')

            # 2. Check CID Mod-11
            if not cid or cid == '-':
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'เลขประจำตัวประชาชน', cid, matched_pdf.get('cid') if matched_pdf else '-', 'เลขประจำตัวประชาชนว่าง')
            elif not extractor.is_valid_thai_cid(cid):
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'เลขประจำตัวประชาชน', cid, matched_pdf.get('cid') if matched_pdf else '-', 'เลขบัตรประชาชน 13 หลักไม่ผ่านการตรวจสอบ Checksum (อาจมีตัวเลขผิด)')

            # 3. Check HID Mod-11 & cross-check (skip empty HID check for ท.ร.12 which does not have a house registration ID)
            hid = er['hid']
            pdf_hid = matched_pdf.get('hid', '') if matched_pdf else ''
            is_tr12_row = bool(matched_pdf and matched_pdf.get('form_type') == 'TR12')
            if not hid or hid == '-':
                if not is_tr12_row:
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'รหัสประจำบ้าน', hid, pdf_hid, 'รหัสประจำบ้านว่าง')
            elif not extractor.is_valid_thai_hid(hid):
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'รหัสประจำบ้าน', hid, pdf_hid, 'รหัสประจำบ้าน 11 หลักไม่ผ่านการตรวจสอบ Checksum (อาจมีตัวเลขผิด)')
            elif pdf_hid and pdf_hid != '-' and _digits_only(hid) != _digits_only(pdf_hid) and extractor.is_valid_thai_hid(pdf_hid):
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'รหัสประจำบ้าน', hid, pdf_hid, 'รหัสประจำบ้านใน Excel ไม่ตรงกับที่อ่านได้จาก PDF')

            # 4. Check Name (STRICT exact-character comparison preserving every Thai vowel & tone mark!)
            pdf_name = matched_pdf.get('full_name', '') if matched_pdf else ''
            if not name:
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'ชื่อ-นามสกุล', name, pdf_name, 'ไม่มีชื่อ-นามสกุล')
            elif any(tok in name.split() for tok in ('ชื่อ', 'ซื้อ', 'เพศ')):
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'ชื่อ-นามสกุล', name, pdf_name, 'ชื่อ-นามสกุลมีคำหัวข้อแบบฟอร์ม (ชื่อ/เพศ) ติดค้างอยู่')
            elif extractor._has_vowelless_thai_garble(name) or _has_leading_combining_mark(name):
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'ชื่อ-นามสกุล', name, pdf_name, 'ชื่อ-นามสกุลมีสระ/วรรณยุกต์หายหรือผิดรูปแบบภาษาไทย กรุณาตรวจสอบกับต้นฉบับ')
            elif pdf_name and _exact_thai_name_cmp(name) != _exact_thai_name_cmp(pdf_name):
                sim_n = _name_similarity(name, pdf_name)
                sev_n = 'error' if sim_n < 0.85 else 'warning'
                _add_issue(sev_n, seq, erow, pdf_pg_lbl, cid, name, 'ชื่อ-นามสกุล', name, pdf_name, 'ตัวสะกด/สระ/วรรณยุกต์ของชื่อ-นามสกุลใน Excel แตกต่างจากที่อ่านได้จาก PDF (300 DPI)')

            # 5. Check DOB & Age
            dob = er['dob']
            age = er['age']
            pdf_dob = matched_pdf.get('dob', '') if matched_pdf else ''
            pdf_age = matched_pdf.get('age', '') if matched_pdf else ''
            if not dob or dob == '-':
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'วันเดือนปีเกิด', dob, pdf_dob, 'วันเดือนปีเกิดว่าง')
            elif pdf_dob and _digits_only(dob) != _digits_only(pdf_dob):
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'วันเดือนปีเกิด', dob, pdf_dob, 'วันเดือนปีเกิดใน Excel ไม่ตรงกับ PDF')
            elif re.fullmatch(r'\d{4}', dob.strip()):
                _add_issue('warning', seq, erow, pdf_pg_lbl, cid, name, 'วันเดือนปีเกิด', dob, pdf_dob, 'วันเดือนปีเกิดมีเฉพาะปี พ.ศ. (ไม่มีวัน/เดือน) กรุณาตรวจสอบกับเอกสารต้นฉบับ')
            if not age or age == '-':
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'อายุ', age, pdf_age, 'อายุว่าง')
            elif age.isdigit():
                m_by = re.search(r'(24\d{2}|25\d{2})', dob or '')
                if m_by:
                    py = 2569
                    m_py = re.search(r'(25\d{2})', er.get('print_date') or (matched_pdf.get('print_date', '') if matched_pdf else ''))
                    if m_py:
                        py = int(m_py.group(1))
                    exp_age = py - int(m_by.group(1))
                    if abs(int(age) - exp_age) > 3:
                        _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'อายุ', age, pdf_age or str(exp_age), f'อายุ ({age}) ไม่สอดคล้องกับปีเกิด พ.ศ. {m_by.group(1)} (ควรอยู่ราว {exp_age-1}-{exp_age} ปี)')

            # 6. Check Mother & Father (name + CID — STRICT exact-character comparison!)
            for role_lbl, mk, mck in [('มารดา', 'mother_name', 'mother_cid'), ('บิดา', 'father_name', 'father_cid')]:
                ex_p = er.get(mk, '')
                ex_pc = er.get(mck, '')
                pdf_p = matched_pdf.get(mk, '') if matched_pdf else ''
                pdf_pc = matched_pdf.get(mck, '') if matched_pdf else ''

                if (not ex_p or ex_p == '-') and pdf_p and pdf_p != '-':
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, f'ชื่อ{role_lbl}', ex_p, pdf_p, f'ใน Excel ไม่ได้ใส่ชื่อ{role_lbl} แต่ใน PDF ระบุว่า "{pdf_p}"')
                elif ex_p and (ex_p in bad_labels or any(ex_p.startswith(lb) for lb in ('มารดาชื่อ', 'บิดาชื่อ', 'ชชื่อ', 'ขชื่อ', 'ชซื้อ', 'ชซีอ', 'ชีอ', 'ชีือ', 'ขีือ', 'ซีือ'))):
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, f'ชื่อ{role_lbl}', ex_p, pdf_p, f'ชื่อ{role_lbl}มีคำหัวข้อแบบฟอร์มติดค้างอยู่ (ไม่ใช่ชื่อจริง)')
                elif ex_p and (extractor._has_vowelless_thai_garble(ex_p) or _has_leading_combining_mark(ex_p)):
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, f'ชื่อ{role_lbl}', ex_p, pdf_p, f'ชื่อ{role_lbl}มีสระ/วรรณยุกต์หายหรือผิดรูปแบบภาษาไทย')
                elif ex_p and pdf_p and _exact_thai_name_cmp(ex_p) != _exact_thai_name_cmp(pdf_p):
                    sim_p = _name_similarity(ex_p, pdf_p)
                    sev_p = 'error' if sim_p < 0.78 else 'warning'
                    _add_issue(sev_p, seq, erow, pdf_pg_lbl, cid, name, f'ชื่อ{role_lbl}', ex_p, pdf_p, f'ชื่อ{role_lbl}ใน Excel ("{ex_p}") แตกต่างจากใน PDF ("{pdf_p}")')

                if ex_pc and ex_pc != '-' and not extractor.is_valid_thai_cid(ex_pc):
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, f'เลขบัตร{role_lbl}', ex_pc, pdf_pc, f'เลขบัตรประชาชน{role_lbl}ไม่ผ่าน Checksum Mod-11')
                elif (not ex_pc or ex_pc == '-') and pdf_pc and pdf_pc != '-' and extractor.is_valid_thai_cid(pdf_pc):
                    _add_issue('warning', seq, erow, pdf_pg_lbl, cid, name, f'เลขบัตร{role_lbl}', ex_pc, pdf_pc, f'ใน Excel ไม่มีเลขบัตร{role_lbl} แต่ใน PDF พบ "{pdf_pc}"')

            # 7. Check Address + House Number cross-check + Official Thailand DOPA 7,436-subdistrict validation
            addr = er['address']
            pdf_addr = matched_pdf.get('address', '') if matched_pdf else ''
            if not addr or addr == '-':
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'ที่อยู่ตามทะเบียนบ้าน', addr, pdf_addr, 'ที่อยู่ว่าง')
            else:
                if addr.startswith(('ที่อยู่', 'ทีอยู่', 'ทิอยู่', 'ทือยู่')):
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'ที่อยู่ตามทะเบียนบ้าน', addr, pdf_addr, 'ที่อยู่มีคำว่า "ที่อยู่" ติดนำหน้าอยู่')

                # Cross-check house number & Moo directly against PDF (catches 221116 vs 221/16, 94444 vs 944/4, etc.!)
                ex_comp = extractor.parse_address_components(addr)
                ex_no = ex_comp.get('addr_no', '')
                pdf_no = (matched_pdf.get('addr_no', '') if matched_pdf else '')
                if pdf_no and ex_no and ex_no != pdf_no:
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'บ้านเลขที่ (ในที่อยู่)', ex_no, pdf_no, f'บ้านเลขที่ใน Excel ("{ex_no}") ไม่ตรงกับใน PDF ("{pdf_no}") — อาจตกเครื่องหมาย /')
                elif not pdf_no and re.fullmatch(r'\d{5,}', ex_no or ''):
                    _add_issue('warning', seq, erow, pdf_pg_lbl, cid, name, 'บ้านเลขที่ (ในที่อยู่)', ex_no, 'ตรวจสอบเครื่องหมาย /', f'บ้านเลขที่มี {len(ex_no)} หลักติดกันโดยไม่มีเครื่องหมาย / กรุณาตรวจสอบกับต้นฉบับ')

                ex_moo = ex_comp.get('moo', '-')
                pdf_moo = (matched_pdf.get('moo', '-') if matched_pdf else '-')
                if pdf_moo and pdf_moo != '-' and ex_moo != pdf_moo:
                    _add_issue('warning', seq, erow, pdf_pg_lbl, cid, name, 'หมู่ที่ (ในที่อยู่)', ex_moo, pdf_moo, f'หมู่ที่ใน Excel ("{ex_moo}") ไม่ตรงกับใน PDF ("{pdf_moo}")')
                # Parse raw components WITHOUT snapping to detect typos in Excel's address!
                raw_sub_m = re.search(r'(?:^|\s)(?:ต\.|ตำบล|แขวง)\s*([^\s/]+)', addr)
                raw_sub = raw_sub_m.group(1).rstrip('.,:-') if raw_sub_m else ''
                d_str = addr[raw_sub_m.end():] if raw_sub_m else addr
                raw_dist_m = re.search(r'(?:^|\s)(?:อ\.|อำเภอ|เขต)\s*([^\s/]+)', d_str)
                raw_dist = raw_dist_m.group(1).rstrip('.,:-') if raw_dist_m else ''
                raw_prov_m = re.search(r'(?:^|\s)(?:จ\.?|จังหวัด)\s*([^\s/]+)\s*$', addr)
                raw_prov = raw_prov_m.group(1).rstrip('.,:-') if raw_prov_m else ('กรุงเทพมหานคร' if 'กรุงเทพมหานคร' in addr else '')

                if dopa_tree:
                    s_fix, d_fix, p_fix = extractor.normalize_thai_location(raw_sub, raw_dist, raw_prov)
                    if raw_prov and raw_prov not in dopa_tree:
                        _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'จังหวัด (ในที่อยู่)', raw_prov, p_fix, f'ชื่อจังหวัดสะกดไม่ตรงทะเบียนกรมการปกครอง (ควรเป็น "{p_fix}")')
                    elif raw_dist and p_fix in dopa_tree and raw_dist not in dopa_tree[p_fix]:
                        _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'อำเภอ/เขต (ในที่อยู่)', raw_dist, d_fix, f'ชื่ออำเภอ/เขตใน จ.{p_fix} สะกดไม่ตรงทะเบียน (ควรเป็น "{d_fix}")')
                    elif raw_sub and p_fix in dopa_tree and d_fix in dopa_tree[p_fix] and raw_sub not in dopa_tree[p_fix][d_fix]:
                        _add_issue('warning', seq, erow, pdf_pg_lbl, cid, name, 'ตำบล/แขวง (ในที่อยู่)', raw_sub, s_fix, f'ชื่อตำบล/แขวงใน อ.{d_fix} จ.{p_fix} สะกดไม่ตรงทะเบียน (ควรเป็น "{s_fix}")')

            # 8. Check Registration Office
            reg = er['reg_office']
            pdf_reg = matched_pdf.get('reg_office', '') if matched_pdf else ''
            if not reg or reg == '-' or reg == 'สำนักทะเบียน':
                _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'สำนักทะเบียน', reg, pdf_reg, 'สำนักทะเบียนว่างหรือขึ้นแค่คำว่า "สำนักทะเบียน"')

            # 8b. Check บันทึกเพิ่มเติม (especially deceased / จำหน่ายชื่อ)
            pdf_rem = (matched_pdf.get('person_status', '') if matched_pdf else '').strip()
            ex_rem = (er.get('person_status', '') or '').strip()
            if pdf_rem and ('ตาย' in pdf_rem or 'จำหน่าย' in pdf_rem or 'ทะเบียนบ้านกลาง' in pdf_rem):
                if not ex_rem:
                    _add_issue('error', seq, erow, pdf_pg_lbl, cid, name, 'บันทึกเพิ่มเติม', '(ว่าง)', pdf_rem, 'เอกสารระบุบันทึกเพิ่มเติม (จำหน่ายชื่อ/ตาย/ทะเบียนบ้านกลาง) แต่ใน Excel ว่าง!')
                elif ('ตาย' in pdf_rem and 'ตาย' not in ex_rem) or (ex_rem != pdf_rem):
                    _add_issue('warning', seq, erow, pdf_pg_lbl, cid, name, 'บันทึกเพิ่มเติม', ex_rem, pdf_rem, 'ข้อความบันทึกเพิ่มเติมใน Excel ไม่ตรงกับ PDF ต้นฉบับ')

        # 9. Report PDF pages missing from Excel!
        for p_i, pr in enumerate(pdf_records):
            if p_i not in used_pdf_indices:
                missing_in_excel_count += 1
                _add_issue(
                    'error', '-', '-', f"หน้า {pr.get('_source_page', p_i + 1)}",
                    pr.get('cid', '-'), pr.get('full_name', '-'),
                    'ตกหล่นจาก Excel', '(ไม่มีใน Excel)', f"{pr.get('cid', '')} {pr.get('full_name', '')}",
                    f"พบรายชื่อนี้ในไฟล์ PDF ({pr.get('_source_file', '')} หน้า {pr.get('_source_page', p_i + 1)}) แต่ไม่มีอยู่ในไฟล์ Excel!"
                )

    else:
        # Land Ownership Verification (PDF <-> Excel)
        pdf_by_key = {}
        pdf_by_cid = {}
        for p_i, pr in enumerate(pdf_records):
            cd = _digits_only(pr.get('cid'))
            dn = _norm_deed(pr.get('deed_no'))
            pdf_by_key.setdefault((cd, dn), []).append((p_i, pr))
            if cd:
                pdf_by_cid.setdefault(cd, []).append((p_i, pr))

        used_pdf_indices = set()
        for er in excel_rows:
            seq = er['seq']
            erow = er['excel_row']
            cid = er['cid']
            cd = er['cid_digits']
            name = er['full_name']
            dn = _norm_deed(er['deed_no'])

            # Match Excel land row to PDF land record
            matched_pdf = None
            matched_p_idx = None
            if (cd, dn) in pdf_by_key:
                for p_i, pr in pdf_by_key[(cd, dn)]:
                    if p_i not in used_pdf_indices:
                        matched_p_idx, matched_pdf = p_i, pr
                        break
            if matched_pdf is None and dn:
                for p_i, pr in enumerate(pdf_records):
                    if p_i not in used_pdf_indices and _norm_deed(pr.get('deed_no')) == dn:
                        if not cd or _digits_only(pr.get('cid')) == cd or _name_similarity(name, pr.get('full_name', '')) >= 0.78:
                            matched_p_idx, matched_pdf = p_i, pr
                            break
            if matched_pdf is None and cd and cd in pdf_by_cid:
                for p_i, pr in pdf_by_cid[cd]:
                    if p_i not in used_pdf_indices:
                        matched_p_idx, matched_pdf = p_i, pr
                        break

            if matched_pdf is not None:
                used_pdf_indices.add(matched_p_idx)
                matched_rows += 1
            else:
                missing_in_pdf_count += 1
                _add_issue('error', seq, erow, '-', cid, name, 'ไม่พบแปลงนี้ใน PDF', f"โฉนด {er['deed_no'] or '-'}", 'ไม่พบ', 'พบแถวข้อมูลนี้ใน Excel แต่ไม่พบรายการที่ตรงกันในไฟล์ PDF ต้นฉบับ')

            if cid and cid != '-' and not extractor.is_valid_thai_cid(cid):
                _add_issue('error', seq, erow, '-', cid, name, 'เลขบัตรประชาชน', cid, matched_pdf.get('cid') if matched_pdf else '-', 'เลขบัตรประชาชน 13 หลักไม่ผ่าน Checksum Mod-11')

            is_found = 'ไม่พบ' not in (er.get('search_result') or '')
            if is_found and not dn and 'อาคารโรงเรือน' not in (er.get('asset_type') or ''):
                _add_issue('warning', seq, erow, '-', cid, name, 'เลขที่โฉนด', er['deed_no'], matched_pdf.get('deed_no') if matched_pdf else '-', 'สถานะพบทรัพย์แต่เลขที่โฉนดว่าง')

            # Cross-check key land fields against PDF
            if matched_pdf is not None:
                if dn and _norm_deed(matched_pdf.get('deed_no')) and dn != _norm_deed(matched_pdf.get('deed_no')):
                    _add_issue('error', seq, erow, '-', cid, name, 'เลขที่โฉนด', er['deed_no'], matched_pdf.get('deed_no'), 'เลขที่โฉนดใน Excel ไม่ตรงกับ PDF')
                for lbl_f, fk in [('หน้าสำรวจ', 'survey_page'), ('เลขที่ดิน', 'land_no'), ('เนื้อที่', 'area_text')]:
                    ev = er.get(fk, '').strip()
                    pv = str(matched_pdf.get(fk, '') or '').strip()
                    if ev and pv and ev != '-' and pv != '-' and re.sub(r'\s+', '', ev) != re.sub(r'\s+', '', pv):
                        _add_issue('warning', seq, erow, '-', cid, name, lbl_f, ev, pv, f'ค่า "{lbl_f}" ใน Excel ไม่ตรงกับที่สกัดได้จาก PDF')

            # Official DOPA geography check for Land rows
            t_raw = er.get('tambon', '').strip()
            a_raw = er.get('amphoe', '').strip()
            p_raw = er.get('province', '').strip()
            if dopa_tree and p_raw and p_raw != '-':
                s_fix, d_fix, p_fix = extractor.normalize_thai_location(
                    '' if t_raw == '-' else t_raw,
                    '' if a_raw == '-' else a_raw,
                    p_raw
                )
                if p_raw not in dopa_tree:
                    _add_issue('error', seq, erow, '-', cid, name, 'จังหวัด', p_raw, p_fix, f'ชื่อจังหวัดสะกดไม่ตรงทะเบียน (ควรเป็น "{p_fix}")')
                elif a_raw and a_raw != '-' and p_fix in dopa_tree and a_raw not in dopa_tree[p_fix]:
                    _add_issue('warning', seq, erow, '-', cid, name, 'อำเภอ/เขต', a_raw, d_fix, f'ชื่ออำเภอ/เขตใน จ.{p_fix} สะกดไม่ตรงทะเบียน (ควรเป็น "{d_fix}")')
                elif t_raw and t_raw != '-' and p_fix in dopa_tree and d_fix in dopa_tree[p_fix] and t_raw not in dopa_tree[p_fix][d_fix]:
                    _add_issue('warning', seq, erow, '-', cid, name, 'ตำบล/แขวง', t_raw, s_fix, f'ชื่อตำบล/แขวงใน อ.{d_fix} จ.{p_fix} สะกดไม่ตรงทะเบียน (ควรเป็น "{s_fix}")')

        # Missing PDF deeds not in Excel
        for p_i, pr in enumerate(pdf_records):
            if p_i not in used_pdf_indices:
                missing_in_excel_count += 1
                _add_issue(
                    'error', '-', '-', '-',
                    pr.get('cid', '-'), pr.get('full_name', '-'),
                    'ตกหล่นจาก Excel', '(ไม่มีใน Excel)',
                    f"โฉนด {pr.get('deed_no', '-')} ({pr.get('province', '-')})",
                    f"พบข้อมูลทรัพย์/รายชื่อนี้ในไฟล์ PDF แต่ไม่มีอยู่ในไฟล์ Excel!"
                )

    error_count = sum(1 for i in issues if i['severity'] == 'error')
    warning_count = sum(1 for i in issues if i['severity'] == 'warning')
    clean_rows = max(0, len(excel_rows) - len(rows_with_issues))

    report = {
        'doc_type': detected_type,
        'summary': {
            'excel_rows': len(excel_rows),
            'pdf_records': len(pdf_records),
            'matched_rows': matched_rows,
            'clean_rows': clean_rows,
            'rows_with_issues': len(rows_with_issues),
            'error_count': error_count,
            'warning_count': warning_count,
            'missing_in_excel_count': missing_in_excel_count,
            'missing_in_pdf_count': missing_in_pdf_count,
            'is_clean': (error_count == 0 and warning_count == 0),
        },
        'issues': issues,
    }

    if report_xlsx_path:
        _export_verification_report_xlsx(report, report_xlsx_path)

    if progress_callback:
        progress_callback(100, 100, 'ตรวจสอบความถูกต้องเสร็จสมบูรณ์!')

    return report


def _index_civil_pdf_pages_fast(pdf_paths, orig_names_map=None, progress_callback=None):
    """
    Fast page indexer for reordering Civil Registration (ท.ร.14/1) PDFs.
    Extracts CID + Name from only the top header band (y=140..330) — 3x faster than full-page OCR!
    Auto-detects 180° upside-down pages as well.
    """
    if isinstance(pdf_paths, str):
        pdf_paths = [pdf_paths]

    page_specs = []
    for path in pdf_paths:
        fname = (orig_names_map or {}).get(path) or os.path.basename(path)
        d = fitz.open(path)
        for pno in range(len(d)):
            page_specs.append((path, fname, pno))
        d.close()

    total_pages = max(len(page_specs), 1)
    units = [None] * len(page_specs)
    workers = max(1, min(extractor.OCR_WORKERS, len(page_specs)))
    batch_size = max(2, workers * 2)
    done_count = 0

    def _ocr_strip(task):
        g_idx, path, fname, pno, pil_img = task
        txt = extractor._ocr_pil_image_tha(pil_img)
        rec = extractor.parse_civil_lines(txt.splitlines(), page_num=pno + 1)
        cid = rec.get('cid', '') if rec else ''
        name = rec.get('full_name', '') if rec else ''
        if not cid:
            cid = extractor.extract_cid_from_str(txt)
        return g_idx, cid, name

    pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    try:
        for b_start in range(0, len(page_specs), batch_size):
            b_end = min(len(page_specs), b_start + batch_size)
            ocr_batch = []
            # Group open by path inside this mini-batch
            open_local = {}
            try:
                for g_idx in range(b_start, b_end):
                    path, fname, pno = page_specs[g_idx]
                    if path not in open_local:
                        open_local[path] = fitz.open(path)
                    page = open_local[path][pno]
                    native = page.get_text("text").strip()
                    if len(native) > 30:
                        rec = extractor.parse_civil_lines(native.splitlines(), page_num=pno + 1)
                        cid = (rec.get('cid', '') if rec else '') or extractor.extract_cid_from_str(native)
                        name = rec.get('full_name', '') if rec else ''
                        units[g_idx] = {
                            'pages': [(path, pno)],
                            'file_name': fname,
                            'orig_page_label': f"{fname} (หน้า {pno + 1})" if len(pdf_paths) > 1 else f"หน้า {pno + 1}",
                            'cid': cid,
                            'cid_digits': _digits_only(cid),
                            'name': name,
                            'is_blank': False,
                        }
                        done_count += 1
                        if progress_callback:
                            progress_callback(done_count, total_pages)
                        continue

                    # Crop top CID+Name band (y=140..340) at 200 DPI for ultra-fast indexing
                    r = page.rect
                    clip = fitz.Rect(20, 140, max(r.width - 15, 200), min(340, r.height - 50))
                    pix = page.get_pixmap(dpi=200, colorspace=fitz.csGRAY, clip=clip)
                    img = Image.frombytes("L", [pix.width, pix.height], pix.samples)
                    hist = img.histogram()
                    if sum(hist[:215]) < 250:
                        # Check full body to distinguish genuine blank vs upside-down 180° page
                        full_clip = fitz.Rect(20, 80, max(r.width - 15, 200), min(r.height - 70, 710))
                        fpix = page.get_pixmap(dpi=100, colorspace=fitz.csGRAY, clip=full_clip)
                        fimg = Image.frombytes("L", [fpix.width, fpix.height], fpix.samples)
                        if sum(fimg.histogram()[:215]) < 150:
                            units[g_idx] = {
                                'pages': [(path, pno)],
                                'file_name': fname,
                                'orig_page_label': f"หน้า {pno + 1}",
                                'cid': '',
                                'cid_digits': '',
                                'name': '(หน้าว่าง)',
                                'is_blank': True,
                            }
                            done_count += 1
                            if progress_callback:
                                progress_callback(done_count, total_pages)
                            continue
                        # Likely upside-down 180° -> crop mirrored bottom band and rotate 180!
                        m_clip = fitz.Rect(15, max(r.height - 340, 50), max(r.width - 20, 200), max(r.height - 140, 120))
                        mpix = page.get_pixmap(dpi=200, colorspace=fitz.csGRAY, clip=m_clip)
                        img = Image.frombytes("L", [mpix.width, mpix.height], mpix.samples).rotate(180)
                        hist = img.histogram()

                    lut, _ = extractor._select_adaptive_lut(hist, img.width * img.height)
                    ocr_batch.append((g_idx, path, fname, pno, img.point(lut)))

                if ocr_batch:
                    if pool is None:
                        results = [_ocr_strip(item) for item in ocr_batch]
                    else:
                        futs = [pool.submit(_ocr_strip, item) for item in ocr_batch]
                        results = [f.result() for f in as_completed(futs)]
                    for g_idx, cid, name in results:
                        path, fname, pno = page_specs[g_idx]
                        # Fallback: if CID & Name both failed, try 180° rotated top band
                        if not cid and not name:
                            page = open_local[path][pno]
                            r = page.rect
                            m_clip = fitz.Rect(15, max(r.height - 340, 50), max(r.width - 20, 200), max(r.height - 140, 120))
                            mpix = page.get_pixmap(dpi=200, colorspace=fitz.csGRAY, clip=m_clip)
                            mimg = Image.frombytes("L", [mpix.width, mpix.height], mpix.samples).rotate(180)
                            mlut, _ = extractor._select_adaptive_lut(mimg.histogram(), mimg.width * mimg.height)
                            mtxt = extractor._ocr_pil_image_tha(mimg.point(mlut))
                            mrec = extractor.parse_civil_lines(mtxt.splitlines(), page_num=pno + 1)
                            cid = (mrec.get('cid', '') if mrec else '') or extractor.extract_cid_from_str(mtxt)
                            name = mrec.get('full_name', '') if mrec else ''

                        units[g_idx] = {
                            'pages': [(path, pno)],
                            'file_name': fname,
                            'orig_page_label': f"{fname} (หน้า {pno + 1})" if len(pdf_paths) > 1 else f"หน้า {pno + 1}",
                            'cid': cid,
                            'cid_digits': _digits_only(cid),
                            'name': name,
                            'is_blank': False,
                        }
                        done_count += 1
                        if progress_callback:
                            progress_callback(done_count, total_pages)
            finally:
                for d_obj in open_local.values():
                    try:
                        d_obj.close()
                    except Exception:
                        pass
            del ocr_batch
            gc.collect()
    finally:
        if pool is not None:
            pool.shutdown(wait=True)

    return [u for u in units if u is not None and not u.get('is_blank')]


def _index_land_pdf_units(pdf_paths, orig_names_map=None, progress_callback=None):
    """
    Indexes Land PDF(s) into logical per-person page blocks:
    Each block = [Summary Page (+ Summary Cont) + Matched Detail Pages (+ Detail Cont)].
    Orphan detail pages form their own blocks so no page is ever lost.
    """
    all_pages_meta = land_extractor._classify_pdf_pages_fast(
        pdf_paths, progress_callback=progress_callback, orig_names_map=orig_names_map
    )
    land_extractor._attach_detail_continuations(all_pages_meta)
    attached_cont_ids = {id(cp) for p in all_pages_meta if p['page_type'] == 'detail' for cp in p.get('detail_cont_pages', [])}

    summary_groups = []
    current_sum = None
    detail_pool = []
    other_pages = []

    for p_info in all_pages_meta:
        if id(p_info) in attached_cont_ids:
            continue
        pt = p_info['page_type']
        if pt == 'summary':
            current_sum = {'summary': p_info, 'cont_pages': []}
            summary_groups.append(current_sum)
        elif pt == 'summary_cont':
            if current_sum is not None:
                current_sum['cont_pages'].append(p_info)
                if p_info.get('summary_items'):
                    ex = {it['seq'] for it in current_sum['summary']['summary_items']}
                    for it in p_info['summary_items']:
                        if it['seq'] not in ex:
                            current_sum['summary']['summary_items'].append(it)
                            ex.add(it['seq'])
            else:
                other_pages.append(p_info)
        elif pt == 'detail':
            detail_pool.append(p_info)
        else:
            if current_sum is not None:
                current_sum['cont_pages'].append(p_info)
            else:
                other_pages.append(p_info)

    used_details = set()
    prematched = {}
    for grp in summary_groups:
        sp = grp['summary']
        for i_idx, s_item in enumerate(sp['summary_items']):
            mdp = land_extractor._match_detail_page_for_summary_item(
                s_item, detail_pool, used_details, sp.get('cid', ''), sp.get('owner_name', '')
            )
            if mdp:
                used_details.add(id(mdp))
                prematched[(id(grp), i_idx)] = mdp

    units = []
    for grp in summary_groups:
        sp = grp['summary']
        pages_list = [(sp['file_path'], sp['page_idx'])]
        for cp in grp['cont_pages']:
            pages_list.append((cp['file_path'], cp['page_idx']))

        deeds = []
        for i_idx, s_item in enumerate(sp['summary_items']):
            if s_item.get('deed_no'):
                deeds.append(_norm_deed(s_item['deed_no']))
            mdp = prematched.get((id(grp), i_idx))
            if mdp:
                pages_list.append((mdp['file_path'], mdp['page_idx']))
                for dcp in mdp.get('detail_cont_pages', []):
                    pages_list.append((dcp['file_path'], dcp['page_idx']))

        # Also attach unmatched details belonging to same person
        cid = sp.get('cid', '')
        owner = sp.get('owner_name', '')
        for dp in detail_pool:
            if id(dp) in used_details:
                continue
            det = dp['detail_data']
            same = (cid and (cid == det.get('cid', '') or cid in det.get('all_cids', []))) or (
                owner and det.get('owner_name') and _name_similarity(owner, det['owner_name']) >= 0.85
            )
            if same:
                used_details.add(id(dp))
                if det.get('deed_no'):
                    deeds.append(_norm_deed(det['deed_no']))
                pages_list.append((dp['file_path'], dp['page_idx']))
                for dcp in dp.get('detail_cont_pages', []):
                    pages_list.append((dcp['file_path'], dcp['page_idx']))

        units.append({
            'pages': pages_list,
            'file_name': sp.get('file_name', ''),
            'orig_page_label': f"{sp.get('file_name', '')} ({len(pages_list)} หน้า)",
            'cid': sp.get('cid_dashed') or cid,
            'cid_digits': _digits_only(cid),
            'name': owner,
            'deeds': deeds,
        })

    # Remaining orphan detail pages as individual units
    for dp in detail_pool:
        if id(dp) not in used_details:
            det = dp['detail_data']
            pages_list = [(dp['file_path'], dp['page_idx'])] + [(cp['file_path'], cp['page_idx']) for cp in dp.get('detail_cont_pages', [])]
            units.append({
                'pages': pages_list,
                'file_name': dp.get('file_name', ''),
                'orig_page_label': f"{dp.get('file_name', '')} (หน้า {dp.get('page_no', 1)})",
                'cid': det.get('cid_dashed') or det.get('cid', ''),
                'cid_digits': _digits_only(det.get('cid', '')),
                'name': det.get('owner_name', ''),
                'deeds': [_norm_deed(det.get('deed_no', ''))] if det.get('deed_no') else [],
            })

    for op in other_pages:
        units.append({
            'pages': [(op['file_path'], op['page_idx'])],
            'file_name': op.get('file_name', ''),
            'orig_page_label': f"{op.get('file_name', '')} (หน้า {op.get('page_no', 1)})",
            'cid': '',
            'cid_digits': '',
            'name': '(หน้าอื่นๆ)',
            'deeds': [],
        })

    return units


def reorder_pdf_by_excel(excel_path, pdf_paths, output_pdf_path, doc_type='auto', orig_names_map=None, pad_to_a4=True, keep_unmatched='append', progress_callback=None):
    """
    Mode 2: Reads target order 1..N from Excel, indexes every person/block in PDF(s),
    and writes a brand-new PDF sorted strictly in Excel order (with optional automatic A4 padding!).
    """
    if isinstance(pdf_paths, str):
        pdf_paths = [pdf_paths]

    detected_type, excel_rows, _ = read_excel_records(excel_path, doc_type=doc_type)

    # Deduplicate consecutive/repeated rows for the SAME person in Land Excel (one person may have multiple deed rows)
    target_order = []
    seen_targets = set()
    for er in excel_rows:
        cd = er['cid_digits']
        nm_key = _norm_name_for_match(er['full_name'])
        if detected_type == 'land':
            person_key = cd if len(cd) == 13 else (nm_key or f"row_{er['excel_row']}")
            if person_key in seen_targets:
                continue
            seen_targets.add(person_key)
        target_order.append(er)

    if progress_callback:
        progress_callback(10, 100, f'อ่านลำดับเป้าหมายจาก Excel สำเร็จ ({len(target_order)} รายชื่อ) กำลังสแกนไฟล์ PDF...')

    def _idx_cb(cur, tot):
        if progress_callback:
            pct = 12 + int((cur / max(tot, 1)) * 68)
            progress_callback(pct, 100, f'กำลังอ่านรายชื่อ/เลขบัตรใน PDF หน้าที่ {cur}/{tot} ({pct}%)...')

    if detected_type == 'land':
        pdf_units = _index_land_pdf_units(pdf_paths, orig_names_map=orig_names_map, progress_callback=_idx_cb)
    else:
        pdf_units = _index_civil_pdf_pages_fast(pdf_paths, orig_names_map=orig_names_map, progress_callback=_idx_cb)

    if progress_callback:
        progress_callback(84, 100, 'กำลังจับคู่ลำดับและจัดเรียงหน้า PDF ใหม่ให้ตรงตามไฟล์ Excel...')

    # Build CID lookup on PDF units
    units_by_cid = {}
    for u_i, u in enumerate(pdf_units):
        if u['cid_digits']:
            units_by_cid.setdefault(u['cid_digits'], []).append(u_i)

    used_unit_indices = set()
    ordered_unit_indices = []
    matched_items = []
    missing_in_pdf = []
    out_page_cursor = 1
    order_changed_count = 0

    for target_pos, er in enumerate(target_order, start=1):
        cd = er['cid_digits']
        name = er['full_name']
        dn = _norm_deed(er.get('deed_no', ''))

        found_idx = None
        match_method = ''

        # Priority 1: Exact 13-digit CID match
        if cd and cd in units_by_cid:
            for u_i in units_by_cid[cd]:
                if u_i not in used_unit_indices:
                    found_idx = u_i
                    match_method = 'เลขบัตรประชาชน 13 หลัก'
                    break

        # Priority 2: Thai Name fuzzy match
        if found_idx is None and name:
            best_sim = 0.0
            best_i = None
            for u_i, u in enumerate(pdf_units):
                if u_i in used_unit_indices:
                    continue
                sim = _name_similarity(name, u.get('name', ''))
                if sim > best_sim:
                    best_sim = sim
                    best_i = u_i
            if best_i is not None and best_sim >= 0.82:
                found_idx = best_i
                match_method = f'ชื่อ-นามสกุล ({int(best_sim * 100)}%)'

        # Priority 3: Deed number match (Land)
        if found_idx is None and dn and detected_type == 'land':
            for u_i, u in enumerate(pdf_units):
                if u_i in used_unit_indices:
                    continue
                if dn in u.get('deeds', []):
                    found_idx = u_i
                    match_method = f'เลขโฉนด {dn}'
                    break

        if found_idx is not None:
            used_unit_indices.add(found_idx)
            ordered_unit_indices.append(found_idx)
            u = pdf_units[found_idx]
            n_pgs = len(u['pages'])
            new_range = f"หน้า {out_page_cursor}" if n_pgs == 1 else f"หน้า {out_page_cursor}-{out_page_cursor + n_pgs - 1}"
            if found_idx + 1 != target_pos:
                order_changed_count += 1
            matched_items.append({
                'excel_seq': er['seq'],
                'excel_row': er['excel_row'],
                'cid': er['cid'] or u.get('cid') or '-',
                'name': name or u.get('name') or '-',
                'orig_pos': found_idx + 1,
                'orig_label': u['orig_page_label'],
                'new_pages': new_range,
                'page_count': n_pgs,
                'match_method': match_method,
                'moved': (found_idx + 1 != target_pos),
            })
            out_page_cursor += n_pgs
        else:
            missing_in_pdf.append({
                'excel_seq': er['seq'],
                'excel_row': er['excel_row'],
                'cid': er['cid'] or '-',
                'name': name or '-',
            })

    unmatched_in_pdf = []
    for u_i, u in enumerate(pdf_units):
        if u_i not in used_unit_indices:
            unmatched_in_pdf.append({
                'orig_pos': u_i + 1,
                'orig_label': u['orig_page_label'],
                'cid': u.get('cid') or '-',
                'name': u.get('name') or '-',
                'page_count': len(u['pages']),
                'kept': (keep_unmatched == 'append'),
            })
            if keep_unmatched == 'append':
                ordered_unit_indices.append(u_i)

    # Write final reordered PDF (streaming open/close for large file batches + optional A4 padding!)
    final_page_tuples = []
    for u_i in ordered_unit_indices:
        final_page_tuples.extend(pdf_units[u_i]['pages'])

    out_doc = fitz.open()
    padded_a4_pages = 0
    keep_open_cache = {}
    use_cache = (len(pdf_paths) <= 80)
    try:
        idx_w = 0
        total_w = len(final_page_tuples)
        while idx_w < total_w:
            cur_path, start_p = final_page_tuples[idx_w]
            end_p = start_p
            while (
                idx_w + 1 < total_w
                and final_page_tuples[idx_w + 1][0] == cur_path
                and final_page_tuples[idx_w + 1][1] == end_p + 1
            ):
                idx_w += 1
                end_p += 1

            if use_cache:
                if cur_path not in keep_open_cache:
                    keep_open_cache[cur_path] = fitz.open(cur_path)
                padded_a4_pages += land_extractor._append_pages_with_a4_padding(
                    out_doc, keep_open_cache[cur_path], start_p, end_p, pad_to_a4=pad_to_a4
                )
            else:
                with open(cur_path, 'rb') as _f:
                    _raw_bytes = _f.read()
                tmp_d = fitz.open(stream=_raw_bytes, filetype="pdf")
                try:
                    padded_a4_pages += land_extractor._append_pages_with_a4_padding(
                        out_doc, tmp_d, start_p, end_p, pad_to_a4=pad_to_a4
                    )
                finally:
                    tmp_d.close()
                    del _raw_bytes
            idx_w += 1

        os.makedirs(os.path.dirname(os.path.abspath(output_pdf_path)), exist_ok=True)
        out_doc.save(output_pdf_path)
        total_out_pages = len(out_doc)
    finally:
        out_doc.close()
        for d_obj in keep_open_cache.values():
            try:
                d_obj.close()
            except Exception:
                pass

    if progress_callback:
        progress_callback(100, 100, 'จัดเรียงไฟล์ PDF ตามลำดับ Excel เสร็จสมบูรณ์!')

    return {
        'doc_type': detected_type,
        'summary': {
            'excel_targets': len(target_order),
            'pdf_units': len(pdf_units),
            'matched_count': len(matched_items),
            'missing_in_pdf_count': len(missing_in_pdf),
            'unmatched_in_pdf_count': len(unmatched_in_pdf),
            'order_changed_count': order_changed_count,
            'total_output_pages': total_out_pages,
            'padded_a4_pages': padded_a4_pages,
            'keep_unmatched': keep_unmatched,
        },
        'matched_items': matched_items,
        'missing_in_pdf': missing_in_pdf,
        'unmatched_in_pdf': unmatched_in_pdf,
    }

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
import os
import re


def _format_canonical_full_name(title, fname, lname, fallback_full=''):
    """Builds canonical full_name strictly from (title, fname, lname) so Sheet 1 and Sheet 2 always agree 100%."""
    t_str = str(title or '').strip()
    fn = str(fname or '').strip()
    ln = str(lname or '').strip()
    if t_str or fn or ln:
        if t_str:
            is_space_title = (
                ('.' in t_str or t_str.endswith('หญิง') or t_str.startswith(('นายหมวด', 'นายกอง', 'นายหมู่', 'จ่าสิบ', 'สิบ', 'ร้อย', 'พัน')))
                and not t_str.startswith(('น.ส.', 'ด.ช.', 'ด.ญ.', 'ม.ร.ว.', 'ม.ล.', 'เด็กหญิง'))
            )
            sep = ' ' if is_space_title else ''
            return f"{t_str}{sep}{fn} {ln}".strip()
        return f"{fn} {ln}".strip()
    return str(fallback_full or '').strip()


def _canonicalize_civil_record(r, seq_idx):
    """Normalizes a single record once so Sheet 1 and Sheet 2 are generated from the exact same data."""
    title = str(r.get('title') or '').strip()
    fname = str(r.get('fname') or '').strip()
    lname = str(r.get('lname') or '').strip()
    full_name = _format_canonical_full_name(title, fname, lname, r.get('full_name', ''))
    return {
        'no': r.get('no', seq_idx),
        'cid': str(r.get('cid') or '').strip(),
        'hid': str(r.get('hid') or '').strip(),
        'title': title,
        'fname': fname,
        'lname': lname,
        'full_name': full_name,
        'gender': str(r.get('gender') or '').strip(),
        'nat': str(r.get('nat') or '').strip(),
        'dob': str(r.get('dob') or '').strip(),
        'age': str(r.get('age') or '').strip(),
        'status': str(r.get('status') or '').strip(),
        'mother_name': str(r.get('mother_name') or '').strip(),
        'mother_cid': str(r.get('mother_cid') or '-').strip() or '-',
        'mother_nat': str(r.get('mother_nat') or '').strip(),
        'father_name': str(r.get('father_name') or '').strip(),
        'father_cid': str(r.get('father_cid') or '-').strip() or '-',
        'father_nat': str(r.get('father_nat') or '').strip(),
        'address': str(r.get('address') or '').strip(),
        'addr_no': str(r.get('addr_no') or '').strip(),
        'moo': str(r.get('moo') or '-').strip() or '-',
        'soi': str(r.get('soi') or '-').strip() or '-',
        'road': str(r.get('road') or '-').strip() or '-',
        'subdistrict': str(r.get('subdistrict') or '').strip(),
        'district': str(r.get('district') or '').strip(),
        'province': str(r.get('province') or '').strip(),
        'reg_office': str(r.get('reg_office') or '').strip(),
        'move_date': str(r.get('move_date') or '-').strip() or '-',
        'issue_office': str(r.get('issue_office') or '').strip(),
        'print_date': str(r.get('print_date') or '').strip(),
        'person_status': str(r.get('person_status') or '').strip(),
    }


def export_records_to_excel(records, output_path):
    wb = openpyxl.Workbook()
    
    # Sheet 1: Standard
    ws1 = wb.active
    ws1.title = 'ข้อมูลแบบมาตรฐาน'
    
    # Sheet 2: Detailed
    ws2 = wb.create_sheet(title='ข้อมูลแบบแยกละเอียด')
    
    header_fill = PatternFill(start_color='1F4E79', end_color='1F4E79', fill_type='solid')
    header_font = Font(name='Segoe UI', size=11, bold=True, color='FFFFFF')
    data_font = Font(name='Segoe UI', size=10)
    thin_side = Side(border_style='thin', color='D9D9D9')
    data_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    center_align = Alignment(horizontal='center', vertical='center')
    left_align = Alignment(horizontal='left', vertical='center')

    # Single canonical dataset shared across both sheets (eliminates any cross-sheet drift!)
    canonical_rows = [_canonicalize_civil_record(r, idx) for idx, r in enumerate(records, start=1)]
    
    # Setup Sheet 1
    headers1 = [
        'ลำดับ', 'เลขประจำตัวประชาชน', 'รหัสประจำบ้าน', 'ชื่อ-นามสกุล', 'เพศ',
        'สัญชาติ', 'วันเดือนปีเกิด', 'อายุ', 'สถานภาพ', 'มารดา', 'เลขบัตรมารดา',
        'สัญชาติมารดา', 'บิดา', 'เลขบัตรบิดา', 'สัญชาติบิดา', 'ที่อยู่ตามทะเบียนบ้าน',
        'สำนักทะเบียน', 'วันที่แจ้ง/ย้ายเข้า', 'สำนักทะเบียนที่ออก', 'วันที่พิมพ์',
        'บันทึกเพิ่มเติม'
    ]
    ws1.append(headers1)
    
    for r in canonical_rows:
        ws1.append([
            r['no'],
            r['cid'],
            r['hid'],
            r['full_name'],
            r['gender'],
            r['nat'],
            r['dob'],
            r['age'],
            r['status'],
            r['mother_name'],
            r['mother_cid'],
            r['mother_nat'],
            r['father_name'],
            r['father_cid'],
            r['father_nat'],
            r['address'],
            r['reg_office'],
            r['move_date'],
            r['issue_office'],
            r['print_date'],
            r['person_status']
        ])
        
    # Setup Sheet 2
    headers2 = [
        'ลำดับ', 'เลขประจำตัวประชาชน', 'รหัสประจำบ้าน', 'คำนำหน้า', 'ชื่อตัว', 'นามสกุล',
        'เพศ', 'สัญชาติ', 'วันเดือนปีเกิด', 'อายุ', 'สถานภาพ',
        'มารดา', 'เลขบัตรมารดา', 'สัญชาติมารดา',
        'บิดา', 'เลขบัตรบิดา', 'สัญชาติบิดา',
        'บ้านเลขที่', 'หมู่ที่', 'ซอย', 'ถนน', 'ตำบล/แขวง', 'อำเภอ/เขต', 'จังหวัด',
        'สำนักทะเบียน', 'วันที่แจ้ง/ย้ายเข้า', 'สำนักทะเบียนที่ออก', 'วันที่พิมพ์',
        'บันทึกเพิ่มเติม'
    ]
    ws2.append(headers2)
    
    for r in canonical_rows:
        ws2.append([
            r['no'],
            r['cid'],
            r['hid'],
            r['title'],
            r['fname'],
            r['lname'],
            r['gender'],
            r['nat'],
            r['dob'],
            r['age'],
            r['status'],
            r['mother_name'],
            r['mother_cid'],
            r['mother_nat'],
            r['father_name'],
            r['father_cid'],
            r['father_nat'],
            r['addr_no'],
            r['moo'],
            r['soi'],
            r['road'],
            r['subdistrict'],
            r['district'],
            r['province'],
            r['reg_office'],
            r['move_date'],
            r['issue_office'],
            r['print_date'],
            r['person_status']
        ])
        
    # Explicitly force Excel TEXT format ('@') on all ID & house-number columns so digits/slashes are NEVER altered
    text_cols_by_sheet = {
        'ข้อมูลแบบมาตรฐาน': {2, 3, 11, 14},
        'ข้อมูลแบบแยกละเอียด': {2, 3, 13, 16, 18, 19},
    }
    for ws in [ws1, ws2]:
        ws.row_dimensions[1].height = 28
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = center_align
        
        remark_fill = PatternFill(start_color='EBF1DE', end_color='EBF1DE', fill_type='solid')
        deceased_font = Font(name='Segoe UI', size=10, bold=True, color='9C0006')
        txt_cols = text_cols_by_sheet.get(ws.title, set())
        for row in ws.iter_rows(min_row=2, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
            ws.row_dimensions[row[0].row].height = 22
            remark_val = str(row[-1].value or '').strip()
            has_remark = bool(remark_val)
            is_deceased_row = ('ตาย' in remark_val or 'จำหน่าย' in remark_val)
            for cell in row:
                if cell.column in txt_cols:
                    cell.number_format = '@'
                    if cell.value is not None:
                        cell.value = str(cell.value)
                cell.font = deceased_font if (is_deceased_row and cell.column == ws.max_column) else data_font
                cell.border = data_border
                if has_remark:
                    cell.fill = remark_fill
                val_str = str(cell.value or '')
                if cell.column == 1 or (cell.column != ws.max_column and len(val_str) <= 6) or cell.column in [5, 6, 8, 9, 11, 12, 14, 15]:
                    cell.alignment = center_align
                else:
                    cell.alignment = left_align

        for col in ws.columns:
            max_len = max(len(str(cell.value or '')) for cell in col)
            col_letter = get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len * 2.0, 12)
            
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb.save(output_path)
    return output_path


def _is_valid_mod11_13(val):
    d = re.sub(r'\D', '', str(val or ''))
    if len(d) != 13:
        return False
    total = sum(int(d[i]) * (13 - i) for i in range(12))
    return (11 - (total % 11)) % 10 == int(d[12])


def _is_valid_mod11_11(val):
    d = re.sub(r'\D', '', str(val or ''))
    if len(d) != 11:
        return False
    total = sum(int(d[i]) * (11 - i) for i in range(10))
    return (11 - (total % 11)) % 10 == int(d[10])


def audit_exported_civil_excel(excel_path, original_filename=''):
    """
    Steps 6 & 7 automatic post-export Excel verification:
    Re-opens the generated .xlsx file and checks:
    1. Row counts in Sheet 1 & Sheet 2 match identically
    2. Cross-sheet field-by-field consistency (Sheet 1 == Sheet 2)
    3. All 13-digit CIDs & 11-digit HIDs are stored as Text ('@') and pass Mod-11 Checksum
    4. Duplicate CID detection
    5. Missing critical field detection
    6. Sequence range check against original PDF filename (e.g. '467-563.pdf' -> 467..563 = 97)
    """
    wb = openpyxl.load_workbook(excel_path, data_only=False)
    ws1 = wb['ข้อมูลแบบมาตรฐาน']
    ws2 = wb['ข้อมูลแบบแยกละเอียด']

    rows1 = list(ws1.iter_rows(min_row=2, values_only=True))
    rows2 = list(ws2.iter_rows(min_row=2, values_only=True))

    sheet_mismatches = 0
    invalid_cids = []
    invalid_hids = []
    invalid_parent_cids = []
    duplicate_cids = []
    missing_fields = []
    deceased_count = 0
    remark_count = 0
    text_format_ok = True

    # Check Text '@' format on Sheet 1 Col B (CID)
    for row_idx in range(2, ws1.max_row + 1):
        if ws1.cell(row=row_idx, column=2).number_format != '@':
            text_format_ok = False
            break

    seen_cids = {}
    for i in range(max(len(rows1), len(rows2))):
        r1 = rows1[i] if i < len(rows1) else None
        r2 = rows2[i] if i < len(rows2) else None
        seq = (r1[0] if r1 else (r2[0] if r2 else i + 1))

        if r1 is None or r2 is None:
            sheet_mismatches += 1
            continue

        # Cross-sheet consistency check
        s2_name = _format_canonical_full_name(r2[3], r2[4], r2[5])
        if (
            str(r1[1] or '') != str(r2[1] or '')
            or str(r1[2] or '') != str(r2[2] or '')
            or str(r1[3] or '').strip() != s2_name
            or str(r1[9] or '') != str(r2[11] or '')
            or str(r1[12] or '') != str(r2[14] or '')
            or str(r1[20] or '') != str(r2[28] or '')
        ):
            sheet_mismatches += 1

        cid = str(r1[1] or '').strip()
        hid = str(r1[2] or '').strip()
        full_name = str(r1[3] or '').strip()
        mcid = str(r1[10] or '').strip()
        fcid = str(r1[13] or '').strip()
        addr = str(r1[15] or '').strip()
        remark = str(r1[20] or '').strip()

        if remark:
            remark_count += 1
            if 'ตาย' in remark or 'จำหน่าย' in remark:
                deceased_count += 1

        if not cid or not _is_valid_mod11_13(cid):
            invalid_cids.append({'no': seq, 'value': cid or '(ว่าง)'})
        else:
            cid_d = re.sub(r'\D', '', cid)
            if cid_d in seen_cids:
                duplicate_cids.append({'no': seq, 'cid': cid, 'first_no': seen_cids[cid_d]})
            else:
                seen_cids[cid_d] = seq

        if hid and hid != '-' and not _is_valid_mod11_11(hid):
            invalid_hids.append({'no': seq, 'value': hid})
        if mcid and mcid != '-' and not _is_valid_mod11_13(mcid):
            invalid_parent_cids.append({'no': seq, 'field': 'เลขบัตรมารดา', 'value': mcid})
        if fcid and fcid != '-' and not _is_valid_mod11_13(fcid):
            invalid_parent_cids.append({'no': seq, 'field': 'เลขบัตรบิดา', 'value': fcid})

        miss = []
        if not cid:
            miss.append('เลขบัตรประชาชน')
        if not full_name:
            miss.append('ชื่อ-นามสกุล')
        if not addr:
            miss.append('ที่อยู่')
        if miss:
            missing_fields.append({'no': seq, 'fields': miss})

    wb.close()

    # Check filename numeric range (e.g. '467-563.pdf' -> start=467, end=563, expected=97)
    filename_range = None
    if original_filename:
        m_rng = re.search(r'(?<!\d)(\d{1,5})\s*[-–]\s*(\d{1,5})(?!\d)', os.path.basename(original_filename))
        if m_rng:
            st_n, en_n = int(m_rng.group(1)), int(m_rng.group(2))
            if 1 <= st_n < en_n and (en_n - st_n + 1) <= 10000:
                exp_cnt = en_n - st_n + 1
                filename_range = {
                    'start': st_n,
                    'end': en_n,
                    'expected_count': exp_cnt,
                    'actual_count': len(rows1),
                    'diff': len(rows1) - exp_cnt,
                }

    is_clean = (
        len(rows1) == len(rows2)
        and sheet_mismatches == 0
        and len(invalid_cids) == 0
        and len(invalid_hids) == 0
        and len(invalid_parent_cids) == 0
        and len(duplicate_cids) == 0
        and len(missing_fields) == 0
        and text_format_ok
    )

    return {
        'is_clean': is_clean,
        'sheet1_rows': len(rows1),
        'sheet2_rows': len(rows2),
        'sheets_consistent': (len(rows1) == len(rows2) and sheet_mismatches == 0),
        'sheet_mismatches': sheet_mismatches,
        'text_format_ok': text_format_ok,
        'invalid_cids': invalid_cids,
        'invalid_hids': invalid_hids,
        'invalid_parent_cids': invalid_parent_cids,
        'duplicate_cids': duplicate_cids,
        'missing_fields': missing_fields,
        'deceased_count': deceased_count,
        'remark_count': remark_count,
        'filename_range': filename_range,
    }


def export_land_records_to_excel(records, output_path):
    """
    Exports Land Department asset investigation records in the exact 25-column format requested.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Sheet1'

    headers = [
        'ลำดับ',
        'พิมพ์เมื่อ',
        'เลขบัตรประชาชน',
        'รายชื่อ',
        'ผลการสืบทรัพย์',
        'ประเภทหลักประกัน',
        'เลขที่โฉนด',
        'หน้าสำรวจ',
        'เลขที่ดิน',
        'ตำบล/แขวง',
        'อำเภอ/เขต',
        'จังหวัด',
        'อาคารโรงเรือน (ประเภทและเลขที่)',
        'เนื้อที่',
        'ชื่อผู้ถือกรรมสิทธิ์',
        'อายุ',
        'ประเภทการได้มา',
        'ทุนทรัพย์จดทะเบียน (บาท)',
        'ราคาประเมินที่ดิน (บาท)',
        'ราคาประเมินสิ่งปลูกสร้าง (บาท)',
        'ผู้รับจำนอง/ภาระผูกพัน',
        'วงเงินจำนอง (บาท)',
        'สถานะการอายัด',
        'สำนักงานที่ดิน',
        'เบอร์โทรศัพท์'
    ]
    ws.append(headers)

    header_fill = PatternFill(start_color='1F4E79', end_color='1F4E79', fill_type='solid')
    header_font = Font(name='Segoe UI', size=11, bold=True, color='FFFFFF')
    data_font = Font(name='Segoe UI', size=10)
    thin_side = Side(border_style='thin', color='D9D9D9')
    data_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    center_align = Alignment(horizontal='center', vertical='center', wrap_text=True)
    left_align = Alignment(horizontal='left', vertical='center', wrap_text=True)
    right_align = Alignment(horizontal='right', vertical='center', wrap_text=True)

    for r in records:
        ws.append([
            r.get('no', 1),
            r.get('print_date', '-'),
            str(r.get('cid', '-')),
            r.get('full_name', '-'),
            r.get('search_result', 'พบทรัพย์'),
            r.get('asset_type', '-'),
            str(r.get('deed_no', '-')),
            str(r.get('survey_page', '-')),
            str(r.get('land_no', '-')),
            r.get('tambon', '-'),
            r.get('amphoe', '-'),
            r.get('province', '-'),
            r.get('building_info', '-'),
            r.get('area_text', '-'),
            r.get('owner_formatted', '-'),
            str(r.get('age', '-')),
            r.get('acquisition_type', '-'),
            r.get('reg_capital', 0),
            r.get('land_value', 0),
            r.get('building_value', 0),
            r.get('mortgage_info', '-'),
            r.get('mortgage_amount', '-'),
            r.get('seizure_status', 'ไม่มี'),
            r.get('land_office', '-'),
            str(r.get('phone', '-'))
        ])

    ws.row_dimensions[1].height = 28
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = center_align

    for row in ws.iter_rows(min_row=2, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
        # Calculate line count for multiline cells
        max_lines = 1
        for c in row:
            if c.value and '\n' in str(c.value):
                max_lines = max(max_lines, str(c.value).count('\n') + 1)
        ws.row_dimensions[row[0].row].height = max(22, max_lines * 18)

        for cell in row:
            cell.font = data_font
            cell.border = data_border
            col_idx = cell.column
            if col_idx in [1, 2, 3, 5, 7, 8, 9, 14, 16, 17, 25]:
                cell.alignment = center_align
                if col_idx in [3, 25]:
                    cell.number_format = '@'
            elif col_idx in [18, 19, 20]:
                cell.alignment = right_align
                if isinstance(cell.value, (int, float)):
                    cell.number_format = '#,##0'
            else:
                cell.alignment = left_align

    for col in ws.columns:
        col_idx = col[0].column
        col_letter = get_column_letter(col_idx)
        max_line_len = 10
        for cell in col:
            val_str = str(cell.value or '')
            for line in val_str.splitlines():
                max_line_len = max(max_line_len, len(line))
        ws.column_dimensions[col_letter].width = min(max(max_line_len * 1.4, 13), 55)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    wb.save(output_path)
    return output_path

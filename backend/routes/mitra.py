import io
import csv
import re
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, Response
from flask_login import login_required, current_user
from datetime import datetime, timedelta
from sqlalchemy import func
from backend.models import (
    db, Kegiatan, TemplateKegiatan, Mitra, PenugasanMitra, EvaluasiMitra, Activity
)

mitra_bp = Blueprint('mitra', __name__, url_prefix='/mitra')

# 25 Kecamatan Resmi di Kabupaten Banyuwangi (Wilayah Kerja BPS 3510)
KECAMATAN_BANYUWANGI = [
    'Bangorejo', 'Banyuwangi', 'Blimbingsari', 'Cluring', 'Gambiran',
    'Genteng', 'Giri', 'Glagah', 'Glenmore', 'Kabat',
    'Kalibaru', 'Kalipuro', 'Licin', 'Muncar', 'Pesanggaran',
    'Purwoharjo', 'Rogojampi', 'Sempu', 'Siliragung', 'Singojuruh',
    'Songgon', 'Srono', 'Tegaldlimo', 'Tegalsari', 'Wongsorejo'
]

# 5 Tim Kerja Resmi BPS Banyuwangi (sesuai Excel monit_Honor_Mitra_2027.xlsx)
TIM_KERJA_OFFICIAL = [
    'Statistik Sosial',
    'Statistik Produksi',
    'Statistik Distribusi',
    'Neraca Wilayah',
    'PLS',
]

TIM_KERJA_ALIASES = {
    'Statistik Sosial': ['Statistik Sosial', 'Tim Sosial', 'Sosial'],
    'Statistik Produksi': ['Statistik Produksi', 'Tim Produksi', 'Produksi'],
    'Statistik Distribusi': ['Statistik Distribusi', 'Tim Distribusi', 'Distribusi'],
    'Neraca Wilayah': ['Neraca Wilayah', 'Tim Neraca', 'Neraca'],
    'PLS': ['PLS', 'Tim PLS', 'Pengolahan', 'IPDS'],
}

BULAN_LIST = [
    'Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni',
    'Juli', 'Agustus', 'September', 'Oktober', 'November', 'Desember'
]

BULAN_NUM_TO_NAME = {f'{i:02d}': name for i, name in enumerate(BULAN_LIST, 1)}
BULAN_NUM_TO_NAME.update({str(i): name for i, name in enumerate(BULAN_LIST, 1)})
BULAN_NAME_TO_NUM = {name.lower(): f'{i:02d}' for i, name in enumerate(BULAN_LIST, 1)}

JENIS_DETIL_OPTIONS = [
    'Honor petugas',
    'Honor pengajar',
    'Honor pengawas',
    'Honor Inda',
    'Honor Innas',
    'Honor',
    'Transpot Lokal',
]

DEFAULT_SBML_LIMIT = 3500000


def _clean_cell(val):
    if val is None:
        return ''
    s = str(val).strip()
    if s.lower() in ('nan', 'none', '#n/a', 'n/a', '#ref!', '#value!'):
        return ''
    return s


def _parse_int(val, default=0):
    s = _clean_cell(val)
    if not s:
        return default
    # Handle float strings like "111000.0" or formatted "111.000" / "Rp 111,000"
    try:
        return int(round(float(s.replace(',', ''))))
    except ValueError:
        digits = re.sub(r'[^\d]', '', s)
        return int(digits) if digits else default


def _normalize_bulan(val):
    s = _clean_cell(val)
    if not s:
        return ''
    if s in BULAN_NUM_TO_NAME:
        return BULAN_NUM_TO_NAME[s]
    low = s.lower()
    for b in BULAN_LIST:
        if b.lower() == low or b.lower().startswith(low[:3]):
            return b
    return s


def _canonical_tim(val):
    s = _clean_cell(val)
    if not s:
        return ''
    up = s.upper()
    if 'SOSIAL' in up:
        return 'Statistik Sosial'
    if 'PRODUKSI' in up or 'PERTANIAN' in up:
        return 'Statistik Produksi'
    if 'DISTRIBUSI' in up or 'HARGA' in up:
        return 'Statistik Distribusi'
    if 'NERACA' in up or 'WILAYAH' in up:
        return 'Neraca Wilayah'
    if 'PLS' in up or 'PENGOLAHAN' in up or 'IPDS' in up or 'PEMETAAN' in up:
        return 'PLS'
    return s


def _infer_tim_from_aktivitas(aktivitas, nama_kegiatan=''):
    ak = _clean_cell(aktivitas)
    nk = _clean_cell(nama_kegiatan).upper()
    if ak in ('2898', '2899') or any(k in nk for k in ('SKLNP', 'SKNP', 'SKTNP', 'PMTB', 'SEEA', 'NERACA', 'PDRB', 'SKPS')):
        return 'Neraca Wilayah'
    if ak in ('2903',) or any(k in nk for k in ('SUPAS', 'SUSENAS', 'SAKERNAS', 'SOSIAL', 'PODES', 'SERUTI')):
        return 'Statistik Sosial'
    if ak in ('2904', '2905', '2906') or any(k in nk for k in ('KSA', 'UBINAN', 'PERTANIAN', 'PRODUKSI', 'INDUSTRI', 'KONSTRUKSI')):
        return 'Statistik Produksi'
    if ak in ('2902',) or any(k in nk for k in ('SHPB', 'VHTS', 'HARGA', 'DISTRIBUSI', 'PERDAGANGAN', 'ANGKUTAN', 'PARIWISATA')):
        return 'Statistik Distribusi'
    if any(k in nk for k in ('WILKERSTAT', 'PEMETAAN', 'PENGOLAHAN', 'PLS', 'GEOTAGGING')):
        return 'PLS'
    return 'Statistik Distribusi'


def _tim_aliases_for_filter(tim_filter):
    canon = _canonical_tim(tim_filter)
    return TIM_KERJA_ALIASES.get(canon, [tim_filter])


def _parse_tabular_upload(file_storage, preferred_sheets=None):
    """Membaca berkas CSV atau Excel (.xlsx) dan mengembalikan list of dict (key lowercase)."""
    filename = (file_storage.filename or '').lower()
    raw_bytes = file_storage.stream.read()

    if filename.endswith('.xlsx') or filename.endswith('.xlsm'):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        ws = None
        if preferred_sheets:
            for name in preferred_sheets:
                if name in wb.sheetnames:
                    ws = wb[name]
                    break
        if ws is None:
            ws = wb.active

        rows_iter = ws.iter_rows(values_only=True)
        headers = None
        for r in rows_iter:
            if any(c is not None and str(c).strip() != '' for c in r):
                headers = [str(c).strip().lower() if c is not None else '' for c in r]
                break
        if not headers:
            return []

        result = []
        for r in rows_iter:
            if not any(c is not None and str(c).strip() != '' for c in r):
                continue
            row_dict = {}
            for idx, h in enumerate(headers):
                if h and idx < len(r):
                    row_dict[h] = _clean_cell(r[idx])
            result.append(row_dict)
        return result

    # CSV / TXT
    content = None
    for encoding in ['utf-8-sig', 'utf-8', 'latin-1', 'cp1252']:
        try:
            content = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if content is None:
        content = raw_bytes.decode('utf-8', errors='ignore')

    first_line = content.splitlines()[0] if content.splitlines() else ''
    delimiter = ';' if ';' in first_line and ',' not in first_line else ','
    stream = io.StringIO(content, newline=None)
    reader = csv.DictReader(stream, delimiter=delimiter)
    result = []
    for row in reader:
        clean_row = {k.strip().lower(): _clean_cell(v) for k, v in row.items() if k}
        result.append(clean_row)
    return result


def _build_xlsx_response(sheet_name, headers, sample_rows, filename):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(headers)
    header_fill = PatternFill(start_color='1D4ED8', end_color='1D4ED8', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF')
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
    for row in sample_rows:
        ws.append(row)
    for col in ws.columns:
        max_len = max(len(str(c.value or '')) for c in col)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    resp = Response(
        buf.getvalue(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    resp.headers['Content-Disposition'] = f'attachment; filename={filename}'
    return resp


def _bulan_matches(target_bulan, filter_bulan):
    if not filter_bulan or filter_bulan == 'Semua':
        return True
    norm_t = _normalize_bulan(target_bulan)
    norm_f = _normalize_bulan(filter_bulan)
    return norm_t.lower() == norm_f.lower()


@mitra_bp.route('/')
@mitra_bp.route('/dashboard')
@login_required
def dashboard():
    total_mitra = Mitra.query.count()
    total_penugasan = PenugasanMitra.query.count()
    total_kegiatan = Kegiatan.query.count()
    penugasan_selesai = PenugasanMitra.query.filter_by(status='SELESAI').count()
    penugasan_proses = PenugasanMitra.query.filter_by(status='PROSES').count()

    penugasan_terbaru = PenugasanMitra.query.order_by(PenugasanMitra.created_at.desc()).limit(8).all()
    kegiatan_aktif = Kegiatan.query.filter_by(status='BERJALAN').all()

    # Data untuk Chart.js & Matriks: Sebaran Mitra per 25 Kecamatan Banyuwangi
    kec_data = db.session.query(Mitra.kecamatan, func.count(Mitra.id)).group_by(Mitra.kecamatan).all()
    kec_counts = dict(kec_data) if kec_data else {}
    
    sebaran_25_kecamatan = []
    for kec in KECAMATAN_BANYUWANGI:
        sebaran_25_kecamatan.append({
            'kecamatan': kec,
            'count': kec_counts.get(kec, 0)
        })

    active_kec = [(k, c) for k, c in kec_counts.items() if c > 0]
    if active_kec:
        chart_kec_labels = [k[0] for k in active_kec]
        chart_kec_values = [k[1] for k in active_kec]
    else:
        chart_kec_labels = ['Rogojampi', 'Genteng', 'Banyuwangi', 'Muncar', 'Giri', 'Kabat']
        chart_kec_values = [0, 0, 0, 0, 0, 0]

    # Data Performa & Skor Rata-rata
    eval_list = EvaluasiMitra.query.all()
    avg_score = round(sum(e.rata_rata for e in eval_list) / len(eval_list), 1) if eval_list else 0

    # Top Mitra
    top_eval = EvaluasiMitra.query.order_by(EvaluasiMitra.nilai_kualitas.desc()).limit(4).all()

    # Statistik per 5 Tim Kerja BPS (sesuai Excel monit_Honor_Mitra_2027.xlsx)
    all_kegiatans = Kegiatan.query.all()
    count_keg_sosial = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Statistik Sosial'])
    count_keg_produksi = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Statistik Produksi'])
    count_keg_distribusi = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Statistik Distribusi'])
    count_keg_neraca = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Neraca Wilayah'])
    count_keg_pls = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'PLS'])

    all_penugasan = PenugasanMitra.query.all()
    total_honor_all = sum(p.honor_total for p in all_penugasan)
    rasio_selesai = round((penugasan_selesai / total_penugasan * 100), 1) if total_penugasan > 0 else 0

    # Hitung Indikator Mitra Melebihi SBML (per mitra agregat)
    mitra_honor_map = {}
    for p in all_penugasan:
        mitra_honor_map[p.mitra_id] = mitra_honor_map.get(p.mitra_id, 0) + (p.honor_total or 0)
    count_melebihi_sbml = sum(1 for total in mitra_honor_map.values() if total > DEFAULT_SBML_LIMIT)

    return render_template(
        'mitra/dashboard.html',
        total_mitra=total_mitra,
        total_penugasan=total_penugasan,
        total_kegiatan=total_kegiatan,
        penugasan_selesai=penugasan_selesai,
        penugasan_proses=penugasan_proses,
        penugasan_terbaru=penugasan_terbaru,
        kegiatan_aktif=kegiatan_aktif,
        chart_kec_labels=chart_kec_labels,
        chart_kec_values=chart_kec_values,
        avg_score=avg_score,
        top_eval=top_eval,
        count_keg_sosial=count_keg_sosial,
        count_keg_distribusi=count_keg_distribusi,
        count_keg_neraca=count_keg_neraca,
        count_keg_produksi=count_keg_produksi,
        count_keg_pls=count_keg_pls,
        count_melebihi_sbml=count_melebihi_sbml,
        sbml_limit=DEFAULT_SBML_LIMIT,
        total_honor_all=total_honor_all,
        rasio_selesai=rasio_selesai,
        kecamatan_options=KECAMATAN_BANYUWANGI,
        sebaran_25_kecamatan=sebaran_25_kecamatan
    )

@mitra_bp.route('/database')
@login_required
def database():
    search = request.args.get('search', '').strip()
    tahun_filter = request.args.get('tahun', '').strip()
    bulan_filter = request.args.get('bulan', '').strip()
    kegiatan_filter = request.args.get('kegiatan', '').strip()
    kec_filter = request.args.get('kecamatan', '').strip()
    jk_filter = request.args.get('jenis_kelamin', '').strip()

    query = Mitra.query

    # 1. Pencarian teks nama, ID Sobat, NIK, Bank, Rekening, kontak, alamat, atau domisili
    if search:
        query = query.filter(
            (Mitra.nama_lengkap.ilike(f'%{search}%')) | 
            (Mitra.id_sobat.ilike(f'%{search}%')) | 
            (Mitra.nik.ilike(f'%{search}%')) |
            (Mitra.no_rekening.ilike(f'%{search}%')) |
            (Mitra.bank.ilike(f'%{search}%')) |
            (Mitra.kode_kec.ilike(f'%{search}%')) |
            (Mitra.kode_des.ilike(f'%{search}%')) |
            (Mitra.kecamatan.ilike(f'%{search}%')) |
            (Mitra.desa.ilike(f'%{search}%')) |
            (Mitra.alamat.ilike(f'%{search}%')) |
            (Mitra.no_hp.ilike(f'%{search}%')) |
            (Mitra.email.ilike(f'%{search}%'))
        )

    # 2. Filter 3 Parameter Kegiatan: Tahun, Bulan, dan Kegiatan Sensus/Survei
    has_keg_filter = False
    keg_filters = []

    if tahun_filter and tahun_filter != 'Semua':
        try:
            keg_filters.append(Kegiatan.tahun == int(tahun_filter))
            has_keg_filter = True
        except ValueError:
            pass

    if bulan_filter and bulan_filter != 'Semua':
        keg_filters.append(
            (Kegiatan.bulan == bulan_filter) |
            (Kegiatan.tanggal_mulai.cast(db.String).ilike(f'%-{bulan_filter.zfill(2)}-%'))
        )
        has_keg_filter = True

    if kegiatan_filter and kegiatan_filter != 'Semua':
        keg_filters.append(
            (Kegiatan.nama_kegiatan.ilike(f'%{kegiatan_filter}%')) |
            (Kegiatan.kode_kegiatan.ilike(f'%{kegiatan_filter}%'))
        )
        has_keg_filter = True

    if has_keg_filter:
        query = query.join(Mitra.penugasan).join(PenugasanMitra.kegiatan).filter(*keg_filters).distinct()

    # 3. Filter Demografi (Opsional)
    if kec_filter:
        query = query.filter(Mitra.kecamatan == kec_filter)
    if jk_filter:
        query = query.filter(Mitra.jenis_kelamin == jk_filter)

    mitra_list = query.order_by(Mitra.nama_lengkap.asc()).all()

    # Data pendukung filter
    all_kegiatans = Kegiatan.query.all()
    years = sorted(list(set([k.tahun for k in all_kegiatans if k.tahun] + [2024, 2025, 2026, 2027])), reverse=True)
    kegiatan_options = Kegiatan.query.order_by(Kegiatan.nama_kegiatan.asc()).all()
    kecamatans = [k[0] for k in db.session.query(Mitra.kecamatan).distinct().all() if k[0]]

    months = [
        ('01', 'Januari'), ('02', 'Februari'), ('03', 'Maret'), ('04', 'April'),
        ('05', 'Mei'), ('06', 'Juni'), ('07', 'Juli'), ('08', 'Agustus'),
        ('09', 'September'), ('10', 'Oktober'), ('11', 'November'), ('12', 'Desember')
    ]

    return render_template(
        'mitra/database.html', 
        mitra_list=mitra_list, 
        search=search, 
        tahun_filter=tahun_filter,
        bulan_filter=bulan_filter,
        kegiatan_filter=kegiatan_filter,
        kec_filter=kec_filter, 
        jk_filter=jk_filter,
        years=years,
        months=months,
        kegiatan_options=kegiatan_options,
        kecamatans=kecamatans,
        kecamatan_options=KECAMATAN_BANYUWANGI
    )

@mitra_bp.route('/database/create', methods=['POST'])
@login_required
def create_mitra():
    id_sobat = request.form.get('id_sobat', '').strip()
    nama_lengkap = request.form.get('nama_lengkap', '').strip()
    kode_kec = request.form.get('kode_kec', '').strip()
    kode_des = request.form.get('kode_des', '').strip()
    no_rekening = request.form.get('no_rekening', '').strip()
    bank = request.form.get('bank', '').strip()
    nik = request.form.get('nik', '').strip()
    email = request.form.get('email', '').strip()
    alamat = request.form.get('alamat', '').strip()
    no_hp = request.form.get('no_hp', '').strip()
    jenis_kelamin = request.form.get('jenis_kelamin', 'Laki-laki').strip()
    desa = request.form.get('desa', '').strip()
    kecamatan = request.form.get('kecamatan', '').strip() or 'Banyuwangi'
    keahlian = request.form.get('keahlian', 'Pendataan Lapangan (CAPI)').strip()

    if not nama_lengkap:
        flash('Nama Lengkap mitra wajib diisi.', 'danger')
        return redirect(url_for('mitra.database'))

    if not id_sobat:
        seq = Mitra.query.count() + 1
        id_sobat = f"35102027{seq:04d}"
        while Mitra.query.filter_by(id_sobat=id_sobat).first():
            seq += 1
            id_sobat = f"35102027{seq:04d}"
    elif Mitra.query.filter_by(id_sobat=id_sobat).first():
        flash(f'Mitra dengan ID Sobat {id_sobat} sudah terdaftar.', 'warning')
        return redirect(url_for('mitra.database'))

    mitra = Mitra(
        id_sobat=id_sobat,
        nama_lengkap=nama_lengkap,
        kode_kec=kode_kec or None,
        kode_des=kode_des or None,
        no_rekening=no_rekening or None,
        bank=bank or None,
        nik=nik or None,
        email=email or None,
        alamat=alamat or None,
        no_hp=no_hp or None,
        jenis_kelamin=jenis_kelamin,
        desa=desa or None,
        kecamatan=kecamatan,
        keahlian=keahlian
    )
    db.session.add(mitra)
    db.session.commit()
    flash(f'Mitra {nama_lengkap} (ID Sobat: {id_sobat}) berhasil ditambahkan.', 'success')
    return redirect(url_for('mitra.database'))


def _upsert_mitra_rows(rows):
    success_count = 0
    updated_count = 0
    base_seq = Mitra.query.count() + 1

    for row in rows:
        id_sobat = row.get('id sobat') or row.get('id_sobat') or row.get('id mitra') or row.get('id_mitra') or ''
        nama_lengkap = row.get('nama lengkap') or row.get('nama_lengkap') or row.get('nama') or row.get('nama mitra') or ''
        if not nama_lengkap:
            continue

        kode_kec = row.get('kodekec') or row.get('kode_kec') or row.get('kode kec') or ''
        kode_des = row.get('kodedes') or row.get('kode_des') or row.get('kode des') or ''
        no_rekening = row.get('no.rekening') or row.get('no rekening') or row.get('no_rekening') or row.get('rekening') or ''
        bank = row.get('bank') or row.get('nama bank') or ''
        nik = row.get('nik') or ''
        nomor_hp = row.get('nomor_hp') or row.get('nomor hp') or row.get('no_hp') or ''
        jenis_kelamin = row.get('jenis_kelamin') or row.get('jenis kelamin') or ''
        email = row.get('email') or ''
        alamat = row.get('alamat') or ''
        desa = row.get('desa') or ''
        kecamatan = row.get('kecamatan') or ''
        keahlian = row.get('keahlian') or ''

        existing = None
        if id_sobat:
            existing = Mitra.query.filter_by(id_sobat=id_sobat).first()
        if not existing:
            existing = Mitra.query.filter(func.lower(Mitra.nama_lengkap) == nama_lengkap.lower()).first()

        if existing:
            existing.nama_lengkap = nama_lengkap
            if kode_kec: existing.kode_kec = kode_kec
            if kode_des: existing.kode_des = kode_des
            if no_rekening: existing.no_rekening = no_rekening
            if bank: existing.bank = bank
            if nik: existing.nik = nik
            if email: existing.email = email
            if alamat: existing.alamat = alamat
            if nomor_hp: existing.no_hp = nomor_hp
            if jenis_kelamin: existing.jenis_kelamin = jenis_kelamin
            if desa: existing.desa = desa
            if kecamatan: existing.kecamatan = kecamatan
            if keahlian: existing.keahlian = keahlian
            updated_count += 1
        else:
            if not id_sobat:
                id_sobat = f"35102027{base_seq:04d}"
                while Mitra.query.filter_by(id_sobat=id_sobat).first():
                    base_seq += 1
                    id_sobat = f"35102027{base_seq:04d}"
                base_seq += 1
            new_mitra = Mitra(
                id_sobat=id_sobat,
                nama_lengkap=nama_lengkap,
                kode_kec=kode_kec or None,
                kode_des=kode_des or None,
                no_rekening=no_rekening or None,
                bank=bank or None,
                nik=nik or None,
                email=email or None,
                alamat=alamat or None,
                no_hp=nomor_hp or None,
                jenis_kelamin=jenis_kelamin or 'Laki-laki',
                desa=desa or None,
                kecamatan=kecamatan or 'Banyuwangi',
                keahlian=keahlian or 'Pendataan Lapangan (CAPI)'
            )
            db.session.add(new_mitra)
            db.session.flush()
            success_count += 1

    return success_count, updated_count


@mitra_bp.route('/database/template-download')
@login_required
def download_template_mitra():
    fmt = request.args.get('format', 'csv').lower()
    headers = ['No', 'ID Sobat', 'Nama Lengkap', 'KodeKec', 'KodeDes', 'No.Rekening', 'Bank', 'NIK']
    sample_rows = [
        ['1', '351020270001', 'Aan Irawan', '010', '001', '000701012345530', 'BRI', '3510011201900001'],
        ['2', '351020270002', 'Siti Rahmawati', '050', '004', '1430012345678', 'Mandiri', '3510055403920002'],
        ['3', '351020270003', 'Budi Santoso', '120', '002', '0112345678', 'Bank Jatim', '3510121506880003'],
    ]
    if fmt == 'xlsx':
        return _build_xlsx_response('Template Mitra', headers, sample_rows, 'Template_Mitra_BPS_Banyuwangi.xlsx')

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for r in sample_rows:
        writer.writerow(r)
    response = Response(output.getvalue().encode('utf-8-sig'), mimetype='text/csv')
    response.headers['Content-Disposition'] = 'attachment; filename=Template_Mitra_BPS_Banyuwangi.csv'
    return response


@mitra_bp.route('/database/import', methods=['POST'])
@login_required
def import_mitra():
    file = request.files.get('file')
    if not file or not file.filename:
        flash('Silakan pilih berkas CSV/Excel template mitra yang akan diunggah.', 'warning')
        return redirect(url_for('mitra.database'))

    if not (file.filename.lower().endswith('.csv') or file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.txt')):
        flash('Format berkas harus berupa CSV atau Excel (.xlsx).', 'danger')
        return redirect(url_for('mitra.database'))

    try:
        rows = _parse_tabular_upload(file, preferred_sheets=['Template Mitra'])
        success_count, updated_count = _upsert_mitra_rows(rows)
        db.session.commit()
        flash(f'Impor template mitra selesai: {success_count} data mitra baru ditambahkan, {updated_count} diperbarui.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Gagal memproses berkas: {str(e)}', 'danger')

    return redirect(url_for('mitra.database'))

@mitra_bp.route('/database/<int:id>/delete', methods=['POST'])
@login_required
def delete_mitra(id):
    mitra = Mitra.query.get_or_404(id)
    nama = mitra.nama_lengkap
    db.session.delete(mitra)
    db.session.commit()
    flash(f'Data mitra {nama} berhasil dihapus.', 'info')
    return redirect(url_for('mitra.database'))

@mitra_bp.route('/database/<int:id>/toggle', methods=['POST'])
@login_required
def toggle_mitra_status(id):
    mitra = Mitra.query.get_or_404(id)
    mitra.status_aktif = not mitra.status_aktif
    db.session.commit()
    status_str = 'Aktif' if mitra.status_aktif else 'Nonaktif'
    flash(f'Status mitra {mitra.nama_lengkap} diubah menjadi {status_str}.', 'success')
    return redirect(url_for('mitra.database'))

@mitra_bp.route('/penugasan')
@login_required
def penugasan():
    status_filter = request.args.get('status', '').strip()
    search_nama = request.args.get('nama', '').strip()
    kec_filter = request.args.get('kecamatan', '').strip()
    tahun_filter = request.args.get('tahun', '').strip()
    bulan_filter = request.args.get('bulan', '').strip()
    kegiatan_filter = request.args.get('kegiatan', '').strip()
    tim_filter = request.args.get('tim', '').strip()

    query = PenugasanMitra.query
    if status_filter:
        query = query.filter(PenugasanMitra.status == status_filter)
    if search_nama or kec_filter:
        query = query.join(PenugasanMitra.mitra)
        if search_nama:
            query = query.filter(Mitra.nama_lengkap.ilike(f'%{search_nama}%'))
        if kec_filter:
            query = query.filter(Mitra.kecamatan == kec_filter)
    
    # Filter kegiatan properties
    if tahun_filter or bulan_filter or kegiatan_filter or tim_filter:
        query = query.join(PenugasanMitra.kegiatan)
        if tahun_filter and tahun_filter != 'Semua':
            try:
                th = int(tahun_filter)
                query = query.filter((PenugasanMitra.tahun == th) | (Kegiatan.tahun == th))
            except ValueError:
                pass
        if bulan_filter and bulan_filter != 'Semua':
            bln_name = _normalize_bulan(bulan_filter)
            bln_num = BULAN_NAME_TO_NUM.get(bln_name.lower(), bulan_filter.zfill(2))
            query = query.filter(
                (PenugasanMitra.bulan.ilike(bln_name)) |
                (Kegiatan.bulan.ilike(bln_name)) |
                (Kegiatan.bulan == bln_num) |
                (Kegiatan.tanggal_mulai.cast(db.String).ilike(f'%-{bln_num}-%'))
            )
        if kegiatan_filter:
            query = query.filter(
                (Kegiatan.nama_kegiatan.ilike(f'%{kegiatan_filter}%')) |
                (Kegiatan.kode_kegiatan.ilike(f'%{kegiatan_filter}%')) |
                (Kegiatan.id_kegiatan.ilike(f'%{kegiatan_filter}%'))
            )
        if tim_filter and tim_filter != 'Semua':
            query = query.filter(Kegiatan.tim_kerja.in_(_tim_aliases_for_filter(tim_filter)))

    penugasan_list = query.order_by(PenugasanMitra.created_at.desc()).all()
    mitra_options = Mitra.query.filter_by(status_aktif=True).order_by(Mitra.nama_lengkap.asc()).all()
    kegiatan_options = Kegiatan.query.order_by(Kegiatan.nama_kegiatan.asc()).all()
    
    all_kegiatans = Kegiatan.query.all()
    years = sorted(list(set([k.tahun for k in all_kegiatans if k.tahun] + [2024, 2025, 2026, 2027])), reverse=True)

    all_penugasan = PenugasanMitra.query.all()
    total_penugasan_all = len(all_penugasan)
    penugasan_proses_count = sum(1 for p in all_penugasan if p.status != 'SELESAI')
    penugasan_selesai_count = sum(1 for p in all_penugasan if p.status == 'SELESAI')
    total_honor_penugasan = sum(p.honor_total for p in all_penugasan)

    return render_template(
        'mitra/penugasan.html', 
        penugasan_list=penugasan_list, 
        mitra_options=mitra_options, 
        kegiatan_options=kegiatan_options, 
        status_filter=status_filter,
        search_nama=search_nama,
        kec_filter=kec_filter,
        tahun_filter=tahun_filter,
        bulan_filter=bulan_filter,
        kegiatan_filter=kegiatan_filter,
        tim_filter=tim_filter,
        years=years,
        bulan_list=BULAN_LIST,
        tim_options=TIM_KERJA_OFFICIAL,
        jenis_detil_options=JENIS_DETIL_OPTIONS,
        kecamatan_options=KECAMATAN_BANYUWANGI,
        total_penugasan_all=total_penugasan_all,
        penugasan_proses_count=penugasan_proses_count,
        penugasan_selesai_count=penugasan_selesai_count,
        total_honor_penugasan=total_honor_penugasan
    )

@mitra_bp.route('/penugasan/create', methods=['POST'])
@login_required
def create_penugasan():
    mitra_id = request.form.get('mitra_id', type=int)
    kegiatan_id = request.form.get('kegiatan_id', type=int)
    peran = request.form.get('peran', 'PPL').strip() or 'PPL'
    jenis_detil = request.form.get('jenis_detil', '').strip()
    bulan = _normalize_bulan(request.form.get('bulan', '').strip())
    tahun = request.form.get('tahun', type=int)
    target_dokumen = request.form.get('target_dokumen', type=int)
    if target_dokumen is None:
        target_dokumen = request.form.get('volume', 10, type=int)
    honor_total = request.form.get('honor_total', 0, type=int)
    status = request.form.get('status', 'PROSES').strip().upper()
    if status not in ('PROSES', 'SELESAI'):
        status = 'PROSES'
    realisasi_dokumen = request.form.get('realisasi_dokumen', 0, type=int)
    if status == 'SELESAI' and realisasi_dokumen == 0:
        realisasi_dokumen = target_dokumen

    if not mitra_id or not kegiatan_id:
        flash('Mitra dan Kegiatan wajib dipilih.', 'danger')
        return redirect(url_for('mitra.penugasan'))

    keg = Kegiatan.query.get(kegiatan_id)
    if not jenis_detil:
        jenis_detil = (keg.jenis_detil if keg and keg.jenis_detil else 'Honor petugas')
    if not bulan:
        bulan = _normalize_bulan(keg.bulan) if keg and keg.bulan else BULAN_LIST[datetime.utcnow().month - 1]
    if not tahun:
        tahun = (keg.tahun if keg and keg.tahun else datetime.utcnow().year)
    if not honor_total and keg and keg.rupiah_satuan:
        honor_total = (target_dokumen or 0) * (keg.rupiah_satuan or 0)

    penugasan_item = PenugasanMitra(
        mitra_id=mitra_id,
        kegiatan_id=kegiatan_id,
        peran=peran,
        jenis_detil=jenis_detil,
        bulan=bulan,
        tahun=tahun,
        target_dokumen=target_dokumen,
        realisasi_dokumen=realisasi_dokumen,
        honor_total=honor_total,
        status=status,
        created_by=current_user.id
    )
    db.session.add(penugasan_item)
    db.session.commit()
    flash('Penugasan mitra berhasil dibuat.', 'success')
    return redirect(url_for('mitra.penugasan'))

@mitra_bp.route('/penugasan/<int:id>/update-progress', methods=['POST'])
@login_required
def update_penugasan_progress(id):
    p = PenugasanMitra.query.get_or_404(id)
    realisasi = request.form.get('realisasi_dokumen', type=int)
    if realisasi is not None:
        p.realisasi_dokumen = max(0, realisasi)
        if p.realisasi_dokumen >= p.target_dokumen:
            p.status = 'SELESAI'
        else:
            p.status = 'PROSES'
        db.session.commit()
        flash(f'Progres penugasan {p.mitra.nama_lengkap} diperbarui ({p.realisasi_dokumen}/{p.target_dokumen} dokumen).', 'success')
    return redirect(request.referrer or url_for('mitra.penugasan'))

@mitra_bp.route('/penugasan/<int:id>/delete', methods=['POST'])
@login_required
def delete_penugasan(id):
    p = PenugasanMitra.query.get_or_404(id)
    db.session.delete(p)
    db.session.commit()
    flash('Penugasan mitra berhasil dihapus.', 'info')
    return redirect(url_for('mitra.penugasan'))

@mitra_bp.route('/monitoring')
@login_required
def monitoring():
    tim_filter = request.args.get('tim', '').strip()
    tahun_filter = request.args.get('tahun', '').strip()
    bulan_filter = request.args.get('bulan', '').strip()
    kegiatan_filter = request.args.get('kegiatan', '').strip()

    query = Kegiatan.query

    # Filter 5 Tim Kerja BPS: Statistik Sosial, Statistik Produksi, Statistik Distribusi, Neraca Wilayah, PLS
    if tim_filter and tim_filter != 'Semua':
        query = query.filter(Kegiatan.tim_kerja.in_(_tim_aliases_for_filter(tim_filter)))

    # 3 Tab / Filter Search Utama:
    # 1. Tahun
    if tahun_filter and tahun_filter != 'Semua':
        try:
            query = query.filter(Kegiatan.tahun == int(tahun_filter))
        except ValueError:
            pass

    # 2. Bulan
    if bulan_filter and bulan_filter != 'Semua':
        bln_name = _normalize_bulan(bulan_filter)
        bln_num = BULAN_NAME_TO_NUM.get(bln_name.lower(), bulan_filter.zfill(2))
        query = query.filter(
            (Kegiatan.bulan.ilike(bln_name)) |
            (Kegiatan.bulan == bln_num) |
            (Kegiatan.bulan == bulan_filter) |
            (Kegiatan.tanggal_mulai.cast(db.String).ilike(f'%-{bln_num}-%'))
        )

    # 3. Kegiatan (Nama Kegiatan, Kode Kegiatan, atau ID Kegiatan)
    if kegiatan_filter:
        query = query.filter(
            (Kegiatan.nama_kegiatan.ilike(f'%{kegiatan_filter}%')) |
            (Kegiatan.kode_kegiatan.ilike(f'%{kegiatan_filter}%')) |
            (Kegiatan.id_kegiatan.ilike(f'%{kegiatan_filter}%'))
        )

    kegiatan_list = query.order_by(Kegiatan.tanggal_mulai.desc()).all()

    # Hitungan per 5 Tim untuk Badge Tabs
    all_kegiatans = Kegiatan.query.all()
    count_all = len(all_kegiatans)
    count_sosial = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Statistik Sosial'])
    count_produksi = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Statistik Produksi'])
    count_distribusi = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Statistik Distribusi'])
    count_neraca = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'Neraca Wilayah'])
    count_pls = len([k for k in all_kegiatans if _canonical_tim(k.tim_kerja) == 'PLS'])

    # Daftar tahun yang tersedia
    years = sorted(list(set([k.tahun for k in all_kegiatans if k.tahun] + [2024, 2025, 2026, 2027])), reverse=True)

    return render_template(
        'mitra/monitoring.html',
        kegiatan_list=kegiatan_list,
        tim_filter=tim_filter or 'Semua',
        tahun_filter=tahun_filter,
        bulan_filter=bulan_filter,
        kegiatan_filter=kegiatan_filter,
        count_all=count_all,
        count_sosial=count_sosial,
        count_distribusi=count_distribusi,
        count_neraca=count_neraca,
        count_produksi=count_produksi,
        count_pls=count_pls,
        tim_options=TIM_KERJA_OFFICIAL,
        jenis_detil_options=JENIS_DETIL_OPTIONS,
        bulan_list=BULAN_LIST,
        years=years
    )

@mitra_bp.route('/monitoring/create', methods=['POST'])
@login_required
def create_kegiatan():
    kode_kegiatan = request.form.get('kode_kegiatan', '').strip()
    id_kegiatan = request.form.get('id_kegiatan', '').strip()
    nama_kegiatan = request.form.get('nama_kegiatan', '').strip()
    tim_kerja = request.form.get('tim_kerja', 'Statistik Distribusi').strip()
    program = request.form.get('program', '').strip()
    aktivitas = request.form.get('aktivitas', '').strip()
    kro = request.form.get('kro', '').strip()
    ro = request.form.get('ro', '').strip()
    komponen = request.form.get('komponen', '').strip()
    subkomponen = request.form.get('subkomponen', '').strip()
    detil = request.form.get('detil', '').strip()
    jenis_detil = request.form.get('jenis_detil', 'Honor petugas').strip() or 'Honor petugas'
    rupiah_satuan = _parse_int(request.form.get('rupiah_satuan', '0'), 0)
    satuan = request.form.get('satuan', 'DOK').strip() or 'DOK'
    nama_pk = request.form.get('nama_pk', '').strip()
    tahun = request.form.get('tahun', type=int) or datetime.utcnow().year
    bulan = request.form.get('bulan', '').strip()
    tanggal_mulai_raw = request.form.get('tanggal_mulai', '').strip()
    tanggal_selesai_raw = request.form.get('tanggal_selesai', '').strip()

    if not nama_kegiatan or not tanggal_mulai_raw or not tanggal_selesai_raw:
        flash('Nama Kegiatan, Tanggal Mulai, dan Tanggal Selesai wajib diisi.', 'danger')
        return redirect(url_for('mitra.monitoring'))

    try:
        tanggal_mulai = datetime.strptime(tanggal_mulai_raw, '%Y-%m-%d').date()
        tanggal_selesai = datetime.strptime(tanggal_selesai_raw, '%Y-%m-%d').date()
    except Exception:
        flash('Format tanggal tidak valid (gunakan format YYYY-MM-DD).', 'danger')
        return redirect(url_for('mitra.monitoring'))

    if not kode_kegiatan:
        prefix_map = {
            'Statistik Sosial': 'SOS',
            'Statistik Produksi': 'PRD',
            'Statistik Distribusi': 'DIS',
            'Neraca Wilayah': 'NER',
            'PLS': 'PLS',
            'Tim Distribusi': 'DIS',
            'Tim Neraca': 'NER',
            'Tim Produksi': 'PRD',
            'Tim PLS': 'PLS',
        }
        pfx = prefix_map.get(tim_kerja, 'KEG')
        seq = Kegiatan.query.count() + 1
        kode_kegiatan = f"KEG-{pfx}-{tahun}-{seq:03d}"
        while Kegiatan.query.filter_by(kode_kegiatan=kode_kegiatan).first():
            seq += 1
            kode_kegiatan = f"KEG-{pfx}-{tahun}-{seq:03d}"
    elif Kegiatan.query.filter_by(kode_kegiatan=kode_kegiatan).first():
        flash(f'Kegiatan dengan kode {kode_kegiatan} sudah terdaftar.', 'warning')
        return redirect(url_for('mitra.monitoring'))

    keg = Kegiatan(
        kode_kegiatan=kode_kegiatan,
        id_kegiatan=id_kegiatan or kode_kegiatan,
        nama_kegiatan=nama_kegiatan,
        program=program or None,
        aktivitas=aktivitas or None,
        kro=kro or None,
        ro=ro or None,
        komponen=komponen or None,
        subkomponen=subkomponen or None,
        detil=detil or None,
        jenis_detil=jenis_detil,
        rupiah_satuan=rupiah_satuan,
        satuan=satuan,
        nama_pk=nama_pk or None,
        tim_kerja=tim_kerja,
        tahun=tahun,
        bulan=bulan or None,
        tanggal_mulai=tanggal_mulai,
        tanggal_selesai=tanggal_selesai,
        penanggung_jawab_id=current_user.id
    )
    db.session.add(keg)
    db.session.commit()
    flash(f'Kegiatan {nama_kegiatan} ({tim_kerja}) berhasil ditambahkan.', 'success')
    return redirect(url_for('mitra.monitoring'))

@mitra_bp.route('/monitoring/<int:kegiatan_id>')
@login_required
def monitoring_detail(kegiatan_id):
    kegiatan = Kegiatan.query.get_or_404(kegiatan_id)
    penugasans = kegiatan.penugasan_mitra.order_by(PenugasanMitra.created_at.desc()).all()
    aktivitass = kegiatan.aktivitas_pegawai or []
    pengajuans = kegiatan.pengajuan_anggaran or []
    komponens = kegiatan.komponen_anggaran or []

    # Ringkasan 360
    total_target_dok = sum(p.target_dokumen for p in penugasans)
    total_real_dok = sum(p.realisasi_dokumen for p in penugasans)
    progres_dokumen = round((total_real_dok / total_target_dok * 100), 1) if total_target_dok > 0 else 0

    total_honor_mitra = sum(p.honor_total for p in penugasans)
    pegawai_terlibat = len(set(a.pegawai_id for a in aktivitass if a.pegawai_id))
    progres_aktivitas = round(sum(a.persentase_selesai for a in aktivitass) / len(aktivitass), 1) if aktivitass else 0

    total_anggaran_diajukan = sum(p.jumlah_diajukan for p in pengajuans)
    total_anggaran_cair = sum(p.realisasi.jumlah_realisasi for p in pengajuans if p.realisasi)

    return render_template(
        'mitra/monitoring_detail.html',
        kegiatan=kegiatan,
        penugasans=penugasans,
        aktivitass=aktivitass,
        pengajuans=pengajuans,
        komponens=komponens,
        total_target_dok=total_target_dok,
        total_real_dok=total_real_dok,
        progres_dokumen=progres_dokumen,
        total_honor_mitra=total_honor_mitra,
        pegawai_terlibat=pegawai_terlibat,
        progres_aktivitas=progres_aktivitas,
        total_anggaran_diajukan=total_anggaran_diajukan,
        total_anggaran_cair=total_anggaran_cair
    )

@mitra_bp.route('/evaluasi')
@login_required
def evaluasi():
    evaluasi_list = EvaluasiMitra.query.order_by(EvaluasiMitra.created_at.desc()).all()
    penugasan_belum_eval = PenugasanMitra.query.filter(~PenugasanMitra.evaluasi.has()).all()
    mitra_options = Mitra.query.filter_by(status_aktif=True).order_by(Mitra.nama_lengkap.asc()).all()
    kegiatan_options = Kegiatan.query.order_by(Kegiatan.nama_kegiatan.asc()).all()
    return render_template(
        'mitra/evaluasi.html',
        evaluasi_list=evaluasi_list,
        penugasan_belum_eval=penugasan_belum_eval,
        mitra_options=mitra_options,
        kegiatan_options=kegiatan_options
    )

@mitra_bp.route('/evaluasi/create', methods=['POST'])
@login_required
def create_evaluasi():
    penugasan_id = request.form.get('penugasan_id', type=int)
    mitra_id = request.form.get('mitra_id', type=int)
    kegiatan_id = request.form.get('kegiatan_id', type=int)
    nilai_kualitas = request.form.get('nilai_kualitas', 85, type=int)
    nilai_ketepatan = request.form.get('nilai_ketepatan', 85, type=int)
    nilai_kerjasama = request.form.get('nilai_kerjasama', 85, type=int)
    catatan = request.form.get('catatan', '')

    if penugasan_id:
        penugasan = PenugasanMitra.query.get_or_404(penugasan_id)
    elif mitra_id and kegiatan_id:
        penugasan = PenugasanMitra.query.filter_by(mitra_id=mitra_id, kegiatan_id=kegiatan_id).first()
        if not penugasan:
            penugasan = PenugasanMitra(
                mitra_id=mitra_id,
                kegiatan_id=kegiatan_id,
                peran='PPL',
                target_dokumen=10,
                realisasi_dokumen=10,
                honor_total=0,
                status='SELESAI',
                created_by=current_user.id
            )
            db.session.add(penugasan)
            db.session.flush()
    else:
        flash('Pilih penugasan atau pilih Mitra & Kegiatan yang akan dinilai.', 'warning')
        return redirect(url_for('mitra.evaluasi'))

    if penugasan.evaluasi:
        penugasan.evaluasi.nilai_kualitas = nilai_kualitas
        penugasan.evaluasi.nilai_ketepatan = nilai_ketepatan
        penugasan.evaluasi.nilai_kerjasama = nilai_kerjasama
        penugasan.evaluasi.catatan = catatan
        penugasan.evaluasi.evaluator_id = current_user.id
    else:
        eval_item = EvaluasiMitra(
            penugasan_id=penugasan.id,
            mitra_id=penugasan.mitra_id,
            nilai_kualitas=nilai_kualitas,
            nilai_ketepatan=nilai_ketepatan,
            nilai_kerjasama=nilai_kerjasama,
            catatan=catatan,
            evaluator_id=current_user.id
        )
        db.session.add(eval_item)

    penugasan.status = 'SELESAI'
    db.session.commit()
    flash('Penilaian mitra berhasil disimpan dan otomatis masuk ke Laporan & Honor.', 'success')
    return redirect(url_for('mitra.evaluasi'))

@mitra_bp.route('/rekapitulasi')
@login_required
def rekapitulasi():
    # Filter Monitoring Pendapatan Mitra (Sheet 4: TabulasiMonit)
    f_tahun = request.args.get('tahun', 'Semua').strip() or 'Semua'
    f_bulan = request.args.get('bulan', 'Semua').strip() or 'Semua'
    f_tim = request.args.get('tim', 'Semua').strip() or 'Semua'
    f_kegiatan = request.args.get('kegiatan', 'Semua').strip() or 'Semua'
    f_jenis_detil = request.args.get('jenis_detil', 'Semua').strip() or 'Semua'
    f_nama_mitra = request.args.get('nama_mitra', 'Semua').strip() or 'Semua'

    # Filter Indikator Mitra Melebihi SBML (Sheet 5: IndikatorSBML)
    sbml_tahun = request.args.get('sbml_tahun', f_tahun).strip() or 'Semua'
    sbml_bulan = request.args.get('sbml_bulan', f_bulan).strip() or 'Semua'
    sbml_limit = _parse_int(request.args.get('sbml_limit', str(DEFAULT_SBML_LIMIT)), DEFAULT_SBML_LIMIT)
    if sbml_limit <= 0:
        sbml_limit = DEFAULT_SBML_LIMIT

    all_penugasan = PenugasanMitra.query.order_by(PenugasanMitra.created_at.desc()).all()
    all_kegiatans = Kegiatan.query.order_by(Kegiatan.nama_kegiatan.asc()).all()
    mitra_list = Mitra.query.order_by(Mitra.nama_lengkap.asc()).all()

    # 1. Tabulasi Monitoring Pendapatan Mitra (Sheet 4)
    pendapatan_rows = []
    for p in all_penugasan:
        if not p.mitra or not p.kegiatan:
            continue
        row_tahun = p.tahun or p.kegiatan.tahun or 2027
        row_bulan = _normalize_bulan(p.bulan or p.kegiatan.bulan) or 'Januari'
        row_tim = _canonical_tim(p.kegiatan.tim_kerja) or 'Statistik Distribusi'
        row_kegiatan = p.kegiatan.nama_kegiatan or '-'
        row_jenis = p.jenis_detil or p.kegiatan.jenis_detil or 'Honor petugas'
        row_mitra = p.mitra.nama_lengkap or '-'
        row_volume = p.target_dokumen or 0
        row_rupiah = p.honor_total or 0

        if f_tahun != 'Semua' and str(row_tahun) != f_tahun:
            continue
        if f_bulan != 'Semua' and not _bulan_matches(row_bulan, f_bulan):
            continue
        if f_tim != 'Semua' and _canonical_tim(row_tim) != _canonical_tim(f_tim):
            continue
        if f_kegiatan != 'Semua' and row_kegiatan != f_kegiatan:
            continue
        if f_jenis_detil != 'Semua':
            if f_jenis_detil.lower() == 'honor':
                if 'honor' not in row_jenis.lower():
                    continue
            elif row_jenis.lower() != f_jenis_detil.lower():
                continue
        if f_nama_mitra != 'Semua' and row_mitra != f_nama_mitra:
            continue

        pendapatan_rows.append({
            'id': p.id,
            'tahun': row_tahun,
            'bulan': row_bulan,
            'nama_tim': row_tim,
            'kegiatan': row_kegiatan,
            'jenis_detil': row_jenis,
            'nama_mitra': row_mitra,
            'id_sobat': p.mitra.id_sobat,
            'volume': row_volume,
            'rupiah': row_rupiah,
        })

    total_volume_pendapatan = sum(r['volume'] for r in pendapatan_rows)
    total_rupiah_pendapatan = sum(r['rupiah'] for r in pendapatan_rows)

    # 2. Indikator Mitra Melebihi SBML (Sheet 5)
    sbml_agg = {}
    for p in all_penugasan:
        if not p.mitra or not p.kegiatan:
            continue
        row_tahun = p.tahun or p.kegiatan.tahun or 2027
        row_bulan = _normalize_bulan(p.bulan or p.kegiatan.bulan) or 'Januari'
        if sbml_tahun != 'Semua' and str(row_tahun) != sbml_tahun:
            continue
        if sbml_bulan != 'Semua' and not _bulan_matches(row_bulan, sbml_bulan):
            continue

        entry = sbml_agg.setdefault(p.mitra_id, {
            'mitra': p.mitra,
            'nama_mitra': p.mitra.nama_lengkap,
            'id_sobat': p.mitra.id_sobat,
            'volume': 0,
            'rupiah': 0,
            'jumlah_kegiatan': 0,
        })
        entry['volume'] += (p.target_dokumen or 0)
        entry['rupiah'] += (p.honor_total or 0)
        entry['jumlah_kegiatan'] += 1

    sbml_exceeded_rows = sorted(
        [v for v in sbml_agg.values() if v['rupiah'] > sbml_limit],
        key=lambda x: x['rupiah'],
        reverse=True
    )
    total_volume_sbml = sum(r['volume'] for r in sbml_exceeded_rows)
    total_rupiah_sbml = sum(r['rupiah'] for r in sbml_exceeded_rows)

    # 3. Rekapitulasi Evaluasi & Honor Per Mitra
    rekap_data = []
    total_honor_all = 0
    for m in mitra_list:
        penugasan_all = m.penugasan.all()
        eval_all = m.evaluasi_list.all()
        avg_score = round(sum(e.rata_rata for e in eval_all) / len(eval_all), 1) if eval_all else 0
        total_honor = sum(p.honor_total for p in penugasan_all)
        total_honor_all += total_honor

        tugas_selesai = sum(1 for p in penugasan_all if (p.status or '').upper() == 'SELESAI')
        tugas_berjalan = len(penugasan_all) - tugas_selesai
        tim_list = sorted({_canonical_tim(p.kegiatan.tim_kerja) for p in penugasan_all if p.kegiatan and p.kegiatan.tim_kerja})
        kegiatan_list_mitra = []
        seen_keg = set()
        for p in penugasan_all:
            if p.kegiatan and p.kegiatan.nama_kegiatan and p.kegiatan.nama_kegiatan not in seen_keg:
                seen_keg.add(p.kegiatan.nama_kegiatan)
                kegiatan_list_mitra.append(p.kegiatan.nama_kegiatan)

        if avg_score >= 90:
            predikat = "Sangat Baik (A)"
        elif avg_score >= 80:
            predikat = "Baik (B)"
        elif avg_score >= 70:
            predikat = "Cukup (C)"
        elif avg_score > 0:
            predikat = "Kurang (D)"
        else:
            predikat = "Belum Dinilai"

        rekap_data.append({
            'mitra': m,
            'total_tugas': len(penugasan_all),
            'tugas_selesai': tugas_selesai,
            'tugas_berjalan': tugas_berjalan,
            'tim_list': tim_list,
            'kegiatan_list': kegiatan_list_mitra,
            'jumlah_eval': len(eval_all),
            'avg_score': avg_score,
            'predikat': predikat,
            'total_honor': total_honor,
            'melebihi_sbml': total_honor > sbml_limit,
        })

    # Rekapitulasi Sebaran per 25 Kecamatan Kabupaten Banyuwangi
    rekap_25_kecamatan = []
    for kec in KECAMATAN_BANYUWANGI:
        mitras_kec = Mitra.query.filter_by(kecamatan=kec).all()
        tot_mitra_kec = len(mitras_kec)
        mitra_ids = [m.id for m in mitras_kec]
        if mitra_ids:
            tot_tugas_kec = PenugasanMitra.query.filter(PenugasanMitra.mitra_id.in_(mitra_ids)).count()
            tot_honor_kec = sum(p.honor_total for p in PenugasanMitra.query.filter(PenugasanMitra.mitra_id.in_(mitra_ids)).all())
        else:
            tot_tugas_kec = 0
            tot_honor_kec = 0
        rekap_25_kecamatan.append({
            'kecamatan': kec,
            'total_mitra': tot_mitra_kec,
            'total_tugas': tot_tugas_kec,
            'total_honor': tot_honor_kec
        })

    # Rekapitulasi per 5 Tim Kerja Resmi BPS (sesuai Excel)
    tim_meta = [
        ('Statistik Sosial', 'SUPAS, Susenas, Sakernas & Podes', 'users'),
        ('Statistik Produksi', 'KSA Padi/Jagung, Ubinan & Pertanian', 'sprout'),
        ('Statistik Distribusi', 'SHPB, VHTS, Transportasi & Jasa', 'truck'),
        ('Neraca Wilayah', 'PDRB, SKLNP, SKNP, PMTB & SEEA', 'scale'),
        ('PLS', 'Pengolahan Data, Pemetaan & Wilkerstat', 'database'),
    ]
    rekap_tim_kerja = []
    for tim_nama, tim_desc, tim_icon in tim_meta:
        aliases = _tim_aliases_for_filter(tim_nama)
        keg_tim = Kegiatan.query.filter(Kegiatan.tim_kerja.in_(aliases)).all()
        keg_ids = [k.id for k in keg_tim]
        if keg_ids:
            tugas_tim = PenugasanMitra.query.filter(PenugasanMitra.kegiatan_id.in_(keg_ids)).all()
            tot_tugas_tim = len(tugas_tim)
            tot_honor_tim = sum(p.honor_total for p in tugas_tim)
        else:
            tot_tugas_tim = 0
            tot_honor_tim = 0
        rekap_tim_kerja.append({
            'nama': tim_nama,
            'desc': tim_desc,
            'icon': tim_icon,
            'total_kegiatan': len(keg_tim),
            'total_tugas': tot_tugas_tim,
            'total_honor': tot_honor_tim
        })

    total_kegiatan = len(all_kegiatans)
    total_penugasan = len(all_penugasan)
    years_options = sorted(list(set(
        [k.tahun for k in all_kegiatans if k.tahun] +
        [p.tahun for p in all_penugasan if p.tahun] +
        [2025, 2026, 2027]
    )), reverse=True)
    kegiatan_name_options = sorted(list({k.nama_kegiatan for k in all_kegiatans if k.nama_kegiatan}))
    mitra_name_options = sorted(list({m.nama_lengkap for m in mitra_list if m.nama_lengkap}))

    return render_template(
        'mitra/rekapitulasi.html', 
        rekap_data=rekap_data, 
        total_honor_all=total_honor_all,
        rekap_tim_kerja=rekap_tim_kerja,
        total_kegiatan=total_kegiatan,
        total_penugasan=total_penugasan,
        rekap_25_kecamatan=rekap_25_kecamatan,
        kecamatan_options=KECAMATAN_BANYUWANGI,
        # Sheet 4: Monitoring Pendapatan Mitra
        pendapatan_rows=pendapatan_rows,
        total_volume_pendapatan=total_volume_pendapatan,
        total_rupiah_pendapatan=total_rupiah_pendapatan,
        f_tahun=f_tahun,
        f_bulan=f_bulan,
        f_tim=f_tim,
        f_kegiatan=f_kegiatan,
        f_jenis_detil=f_jenis_detil,
        f_nama_mitra=f_nama_mitra,
        # Sheet 5: Monitoring Indikator Mitra Melebihi SBML
        sbml_exceeded_rows=sbml_exceeded_rows,
        total_volume_sbml=total_volume_sbml,
        total_rupiah_sbml=total_rupiah_sbml,
        sbml_tahun=sbml_tahun,
        sbml_bulan=sbml_bulan,
        sbml_limit=sbml_limit,
        # Dropdown options
        years_options=years_options,
        bulan_list=BULAN_LIST,
        tim_options=TIM_KERJA_OFFICIAL,
        kegiatan_name_options=kegiatan_name_options,
        jenis_detil_options=JENIS_DETIL_OPTIONS,
        mitra_name_options=mitra_name_options,
    )

@mitra_bp.route('/template')
@login_required
def template():
    tim_filter = request.args.get('tim', '').strip()
    active_tab = request.args.get('tab', 'kegiatan').strip()

    # Query Template Kegiatan (SBU)
    query_tpl = TemplateKegiatan.query
    if tim_filter and tim_filter != 'Semua':
        query_tpl = query_tpl.filter(TemplateKegiatan.tim_kerja.in_(_tim_aliases_for_filter(tim_filter)))
    template_list = query_tpl.order_by(TemplateKegiatan.created_at.desc()).all()
    
    all_tpls = TemplateKegiatan.query.all()
    count_all = len(all_tpls)
    count_sosial = len([t for t in all_tpls if _canonical_tim(t.tim_kerja) == 'Statistik Sosial'])
    count_distribusi = len([t for t in all_tpls if _canonical_tim(t.tim_kerja) == 'Statistik Distribusi'])
    count_neraca = len([t for t in all_tpls if _canonical_tim(t.tim_kerja) == 'Neraca Wilayah'])
    count_produksi = len([t for t in all_tpls if _canonical_tim(t.tim_kerja) == 'Statistik Produksi'])
    count_pls = len([t for t in all_tpls if _canonical_tim(t.tim_kerja) == 'PLS'])

    # Query Kegiatan untuk Tab 1 (Template Kegiatan / SBU)
    query_keg = Kegiatan.query
    if tim_filter and tim_filter != 'Semua':
        query_keg = query_keg.filter(Kegiatan.tim_kerja.in_(_tim_aliases_for_filter(tim_filter)))
    kegiatan_list = query_keg.order_by(Kegiatan.created_at.desc()).all()
    total_kegiatan = Kegiatan.query.count()

    # Query Mitra untuk Tab 2 (Template Mitra)
    mitra_list = Mitra.query.order_by(Mitra.id.asc()).limit(500).all()
    total_mitra = Mitra.query.count()

    # Query Penugasan untuk Tab 3 (Template Mitra Kegiatan / Penugasan)
    penugasan_list = PenugasanMitra.query.order_by(PenugasanMitra.created_at.desc()).limit(500).all()
    total_penugasan = PenugasanMitra.query.count()

    return render_template(
        'mitra/template.html', 
        template_list=template_list,
        kegiatan_list=kegiatan_list,
        mitra_list=mitra_list,
        penugasan_list=penugasan_list,
        total_kegiatan=total_kegiatan,
        total_mitra=total_mitra,
        total_penugasan=total_penugasan,
        active_tab=active_tab,
        tim_filter=tim_filter or 'Semua',
        count_all=count_all,
        count_sosial=count_sosial,
        count_distribusi=count_distribusi,
        count_neraca=count_neraca,
        count_produksi=count_produksi,
        count_pls=count_pls,
        tim_options=TIM_KERJA_OFFICIAL,
    )

@mitra_bp.route('/template/download-kegiatan')
@login_required
def download_template_kegiatan():
    fmt = request.args.get('format', 'csv').lower()
    headers = [
        'No', 'Program', 'Aktivitas', 'KRO', 'RO', 'Komponen', 'SubKomponen',
        'Detil', 'Jenis Detil', 'Rupiah', 'Satuan', 'Kegiatan', 'Nama Tim', 'Nama PK', 'ID Kegiatan'
    ]
    sample_rows = [
        ['1', '054.01.GG', '2903', 'BMA', '009', '005', 'A', '521213', 'Honor petugas', '75000', 'DOK', 'Petugas Pengolahan SUPAS 2025', 'Statistik Sosial', '', '2903.BMA.009.005.A.521213'],
        ['2', '054.01.GG', '2898', 'BMA', '007', '052', 'A', '521213', 'Honor pengajar', '111000', 'OJP', 'Petugas Pelatihan SKLNP, SKLNPT, Updating Direktori', 'Neraca Wilayah', '', '2898.BMA.007.052.A.521213'],
        ['3', '054.01.GG', '2898', 'BMA', '007', '005', 'A', '521213', 'Honor petugas', '91000', 'DOK', 'Pendataan Lapangan Survei SKLNPT', 'Neraca Wilayah', '', '2898.BMA.007.005.A.521213'],
        ['4', '054.01.GG', '2902', 'BMA', '004', '005', 'A', '521213', 'Honor petugas', '66000', 'DOK', 'Survei Harga Perdagangan Besar (SHPB)', 'Statistik Distribusi', '', '2902.BMA.004.005.A.521213'],
        ['5', '054.01.GG', '2904', 'BMA', '005', '005', 'A', '521213', 'Honor petugas', '50000', 'SGMEN', 'Kerangka Sampel Area (KSA) Padi', 'Statistik Produksi', '', '2904.BMA.005.005.A.521213'],
    ]
    if fmt == 'xlsx':
        return _build_xlsx_response('Template Kegiatan', headers, sample_rows, 'Template_Kegiatan_BPS_Banyuwangi.xlsx')

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for r in sample_rows:
        writer.writerow(r)
    
    response = Response(output.getvalue().encode('utf-8-sig'), mimetype='text/csv')
    response.headers['Content-Disposition'] = 'attachment; filename=Template_Kegiatan_BPS_Banyuwangi.csv'
    return response

@mitra_bp.route('/template/upload-kegiatan', methods=['POST'])
@login_required
def upload_kegiatan():
    file = request.files.get('file')
    if not file or not file.filename:
        flash('Silakan pilih berkas CSV/Excel kegiatan yang ingin diunggah.', 'warning')
        return redirect(url_for('mitra.template', tab='kegiatan'))

    if not (file.filename.lower().endswith('.csv') or file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.txt')):
        flash('Format berkas harus berupa CSV atau Excel (.xlsx).', 'danger')
        return redirect(url_for('mitra.template', tab='kegiatan'))

    try:
        rows = _parse_tabular_upload(file, preferred_sheets=['Template Kegiatan'])
        success_count = 0
        updated_count = 0
        today = datetime.utcnow().date()

        def parse_date(date_str, fallback):
            if not date_str:
                return fallback
            for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
                try:
                    return datetime.strptime(date_str, fmt).date()
                except ValueError:
                    pass
            return fallback

        for clean_row in rows:
            nama_kegiatan = (
                clean_row.get('kegiatan')
                or clean_row.get('nama_kegiatan')
                or clean_row.get('nama kegiatan')
                or clean_row.get('nama')
            )
            if not nama_kegiatan:
                continue

            program = clean_row.get('program', '')
            aktivitas = clean_row.get('aktivitas', '')
            kro = clean_row.get('kro', '')
            ro = clean_row.get('ro', '')
            komponen = clean_row.get('komponen', '')
            subkomponen = clean_row.get('subkomponen', '') or clean_row.get('sub komponen', '')
            detil = clean_row.get('detil', '')
            jenis_detil = clean_row.get('jenis detil', '') or clean_row.get('jenis_detil', '') or 'Honor petugas'
            # Support typo "Rupah" in original Excel sheet as well as "Rupiah"
            rupiah_satuan = _parse_int(clean_row.get('rupiah') or clean_row.get('rupah') or clean_row.get('tarif') or '0', 0)
            satuan = clean_row.get('satuan', '') or 'DOK'
            nama_pk = clean_row.get('nama pk', '') or clean_row.get('nama_pk', '')
            id_kegiatan = clean_row.get('id kegiatan', '') or clean_row.get('id_kegiatan', '')
            kode_kegiatan_in = clean_row.get('kode_kegiatan') or clean_row.get('kode') or ''

            # Tim Kerja: pertahankan nilai persis jika sudah valid, atau infer dari Aktivitas/Nama Kegiatan jika kosong
            tim_input = clean_row.get('nama tim') or clean_row.get('tim_kerja') or clean_row.get('tim kerja') or clean_row.get('tim') or ''
            if tim_input:
                if tim_input in TIM_KERJA_OFFICIAL or tim_input in ('Tim Distribusi', 'Tim Neraca', 'Tim Produksi', 'Tim PLS'):
                    tim_kerja = tim_input
                else:
                    tim_kerja = _canonical_tim(tim_input)
            else:
                tim_kerja = _infer_tim_from_aktivitas(aktivitas, nama_kegiatan)

            tahun_str = clean_row.get('tahun')
            tahun = _parse_int(tahun_str, 2027) if tahun_str else 2027
            bulan = _normalize_bulan(clean_row.get('bulan')) or 'Januari'

            tanggal_mulai = parse_date(clean_row.get('tanggal_mulai') or clean_row.get('tanggal mulai'), today)
            tanggal_selesai = parse_date(clean_row.get('tanggal_selesai') or clean_row.get('tanggal selesai'), today + timedelta(days=30))

            existing = None
            if kode_kegiatan_in:
                existing = Kegiatan.query.filter_by(kode_kegiatan=kode_kegiatan_in).first()
            if not existing:
                existing = Kegiatan.query.filter(
                    func.lower(Kegiatan.nama_kegiatan) == nama_kegiatan.lower(),
                    Kegiatan.jenis_detil == jenis_detil
                ).first()
            if not existing and not id_kegiatan:
                existing = Kegiatan.query.filter_by(nama_kegiatan=nama_kegiatan, tahun=tahun).first()

            if existing:
                existing.nama_kegiatan = nama_kegiatan
                existing.tim_kerja = tim_kerja
                if program: existing.program = program
                if aktivitas: existing.aktivitas = aktivitas
                if kro: existing.kro = kro
                if ro: existing.ro = ro
                if komponen: existing.komponen = komponen
                if subkomponen: existing.subkomponen = subkomponen
                if detil: existing.detil = detil
                if jenis_detil: existing.jenis_detil = jenis_detil
                if rupiah_satuan: existing.rupiah_satuan = rupiah_satuan
                if satuan: existing.satuan = satuan
                if nama_pk: existing.nama_pk = nama_pk
                if id_kegiatan: existing.id_kegiatan = id_kegiatan
                existing.tahun = tahun
                existing.bulan = bulan
                existing.tanggal_mulai = tanggal_mulai
                existing.tanggal_selesai = tanggal_selesai
                updated_count += 1
            else:
                kode_kegiatan = kode_kegiatan_in
                if not kode_kegiatan:
                    prefix_map = {
                        'Statistik Sosial': 'SOS',
                        'Statistik Produksi': 'PRD',
                        'Statistik Distribusi': 'DIS',
                        'Neraca Wilayah': 'NER',
                        'PLS': 'PLS',
                        'Tim Distribusi': 'DIS',
                        'Tim Neraca': 'NER',
                        'Tim Produksi': 'PRD',
                        'Tim PLS': 'PLS',
                    }
                    pfx = prefix_map.get(tim_kerja, 'KEG')
                    seq = Kegiatan.query.count() + success_count + 1
                    kode_kegiatan = f"KEG-{pfx}-{tahun}-{seq:04d}"
                    while Kegiatan.query.filter_by(kode_kegiatan=kode_kegiatan).first():
                        seq += 1
                        kode_kegiatan = f"KEG-{pfx}-{tahun}-{seq:04d}"

                new_keg = Kegiatan(
                    kode_kegiatan=kode_kegiatan,
                    id_kegiatan=id_kegiatan or kode_kegiatan,
                    nama_kegiatan=nama_kegiatan,
                    program=program or None,
                    aktivitas=aktivitas or None,
                    kro=kro or None,
                    ro=ro or None,
                    komponen=komponen or None,
                    subkomponen=subkomponen or None,
                    detil=detil or None,
                    jenis_detil=jenis_detil,
                    rupiah_satuan=rupiah_satuan,
                    satuan=satuan,
                    nama_pk=nama_pk or None,
                    tim_kerja=tim_kerja,
                    tahun=tahun,
                    bulan=bulan,
                    tanggal_mulai=tanggal_mulai,
                    tanggal_selesai=tanggal_selesai,
                    penanggung_jawab_id=current_user.id
                )
                db.session.add(new_keg)
                db.session.flush()
                success_count += 1

        db.session.commit()
        flash(f'Unggah template berhasil! {success_count} kegiatan baru otomatis ditambahkan, {updated_count} diperbarui.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Gagal mengimpor berkas template: {str(e)}', 'danger')

    return redirect(url_for('mitra.template', tab='kegiatan'))

@mitra_bp.route('/template/upload-mitra', methods=['POST'])
@login_required
def upload_mitra_from_template():
    file = request.files.get('file')
    if not file or not file.filename:
        flash('Silakan pilih berkas CSV/Excel template mitra yang akan diunggah.', 'warning')
        return redirect(url_for('mitra.template', tab='mitra'))

    if not (file.filename.lower().endswith('.csv') or file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.txt')):
        flash('Format berkas harus berupa CSV atau Excel (.xlsx).', 'danger')
        return redirect(url_for('mitra.template', tab='mitra'))

    try:
        rows = _parse_tabular_upload(file, preferred_sheets=['Template Mitra'])
        success_count, updated_count = _upsert_mitra_rows(rows)
        db.session.commit()
        flash(f'Unggah template mitra selesai: {success_count} data mitra baru otomatis ditambahkan, {updated_count} diperbarui.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Gagal mengimpor berkas template mitra: {str(e)}', 'danger')

    return redirect(url_for('mitra.template', tab='mitra'))


@mitra_bp.route('/template/download-penugasan')
@login_required
def download_template_penugasan():
    fmt = request.args.get('format', 'csv').lower()
    headers = ['No', 'Nama Tim', 'Kegiatan', 'ID mitra', 'Nama Mitra', 'Jenis Detil', 'Volume', 'Bulan', 'Tahun']
    sample_rows = [
        ['1', 'Statistik Sosial', 'Petugas Pengolahan SUPAS 2025', '', 'Aan Irawan', 'Honor petugas', '4', 'Januari', '2027'],
        ['2', 'Neraca Wilayah', 'Pendataan Lapangan Survei SKLNPT', '351020270002', 'Siti Rahmawati', 'Honor petugas', '15', 'Februari', '2027'],
    ]
    if fmt == 'xlsx':
        return _build_xlsx_response('TemplateMitraKegiatan', headers, sample_rows, 'Template_Penugasan_Mitra_Kegiatan_BPS.xlsx')

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for r in sample_rows:
        writer.writerow(r)
    response = Response(output.getvalue().encode('utf-8-sig'), mimetype='text/csv')
    response.headers['Content-Disposition'] = 'attachment; filename=Template_Penugasan_Mitra_Kegiatan_BPS.csv'
    return response


@mitra_bp.route('/template/upload-penugasan', methods=['POST'])
@login_required
def upload_penugasan():
    file = request.files.get('file')
    if not file or not file.filename:
        flash('Silakan pilih berkas CSV/Excel penugasan mitra yang ingin diunggah.', 'warning')
        return redirect(url_for('mitra.template', tab='penugasan'))

    if not (file.filename.lower().endswith('.csv') or file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.txt')):
        flash('Format berkas harus berupa CSV atau Excel (.xlsx).', 'danger')
        return redirect(url_for('mitra.template', tab='penugasan'))

    try:
        rows = _parse_tabular_upload(file, preferred_sheets=['TemplateMitraKegiatan'])
        success_count = 0
        updated_count = 0
        today = datetime.utcnow().date()

        for row in rows:
            nama_tim = _canonical_tim(row.get('nama tim') or row.get('tim_kerja') or row.get('tim') or 'Statistik Sosial')
            nama_kegiatan = row.get('kegiatan') or row.get('nama kegiatan') or row.get('nama_kegiatan') or ''
            id_mitra_in = row.get('id mitra') or row.get('id_mitra') or row.get('id sobat') or row.get('id_sobat') or ''
            nama_mitra = row.get('nama mitra') or row.get('nama_mitra') or row.get('nama lengkap') or row.get('nama') or ''
            jenis_detil = row.get('jenis detil') or row.get('jenis_detil') or 'Honor petugas'
            volume = _parse_int(row.get('volume') or row.get('target_dokumen') or '1', 1)
            bulan = _normalize_bulan(row.get('bulan')) or 'Januari'
            tahun = _parse_int(row.get('tahun') or '2027', 2027)
            rupiah_in = _parse_int(row.get('rupiah') or row.get('honor') or row.get('honor_total') or '0', 0)

            if not nama_kegiatan or not (nama_mitra or id_mitra_in):
                continue

            # 1. Cari atau buat Mitra
            mitra_obj = None
            if id_mitra_in:
                mitra_obj = Mitra.query.filter_by(id_sobat=id_mitra_in).first()
            if not mitra_obj and nama_mitra:
                mitra_obj = Mitra.query.filter(func.lower(Mitra.nama_lengkap) == nama_mitra.lower()).first()
            if not mitra_obj:
                seq = Mitra.query.count() + 1
                gen_id = id_mitra_in or f"35102027{seq:04d}"
                while Mitra.query.filter_by(id_sobat=gen_id).first():
                    seq += 1
                    gen_id = f"35102027{seq:04d}"
                mitra_obj = Mitra(
                    id_sobat=gen_id,
                    nama_lengkap=nama_mitra or gen_id,
                    kecamatan='Banyuwangi',
                    keahlian='Pendataan Lapangan (CAPI)'
                )
                db.session.add(mitra_obj)
                db.session.flush()

            # 2. Cari atau buat Kegiatan
            keg_obj = Kegiatan.query.filter(func.lower(Kegiatan.nama_kegiatan) == nama_kegiatan.lower()).first()
            if not keg_obj:
                seq_k = Kegiatan.query.count() + 1
                gen_kode = f"KEG-IMP-{tahun}-{seq_k:04d}"
                while Kegiatan.query.filter_by(kode_kegiatan=gen_kode).first():
                    seq_k += 1
                    gen_kode = f"KEG-IMP-{tahun}-{seq_k:04d}"
                keg_obj = Kegiatan(
                    kode_kegiatan=gen_kode,
                    id_kegiatan=gen_kode,
                    nama_kegiatan=nama_kegiatan,
                    tim_kerja=nama_tim,
                    jenis_detil=jenis_detil,
                    tahun=tahun,
                    bulan=bulan,
                    tanggal_mulai=today,
                    tanggal_selesai=today + timedelta(days=30),
                    penanggung_jawab_id=current_user.id
                )
                db.session.add(keg_obj)
                db.session.flush()

            # Hitung Rupiah otomatis dari Volume × Tarif SBU Kegiatan jika tidak diisi manual
            honor_total = rupiah_in if rupiah_in > 0 else (volume * (keg_obj.rupiah_satuan or 0))

            existing_p = PenugasanMitra.query.filter_by(
                mitra_id=mitra_obj.id,
                kegiatan_id=keg_obj.id,
                bulan=bulan,
                tahun=tahun,
                jenis_detil=jenis_detil
            ).first()

            if existing_p:
                existing_p.target_dokumen = volume
                existing_p.honor_total = honor_total
                updated_count += 1
            else:
                new_p = PenugasanMitra(
                    mitra_id=mitra_obj.id,
                    kegiatan_id=keg_obj.id,
                    peran='PPL',
                    jenis_detil=jenis_detil,
                    bulan=bulan,
                    tahun=tahun,
                    target_dokumen=volume,
                    realisasi_dokumen=0,
                    honor_total=honor_total,
                    status='PROSES',
                    created_by=current_user.id
                )
                db.session.add(new_p)
                success_count += 1

        db.session.commit()
        flash(f'Unggah penugasan mitra selesai: {success_count} alokasi baru ditambahkan, {updated_count} diperbarui.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Gagal mengimpor berkas penugasan mitra: {str(e)}', 'danger')

    return redirect(url_for('mitra.template', tab='penugasan'))

@mitra_bp.route('/template/create', methods=['POST'])
@login_required
def create_template():
    nama_template = request.form.get('nama_template')
    jenis_survei = request.form.get('jenis_survei')
    tim_kerja = request.form.get('tim_kerja', 'Tim Distribusi')
    honor_standar = request.form.get('honor_standar', 0, type=int)
    deskripsi = request.form.get('deskripsi', '')

    item = TemplateKegiatan(
        nama_template=nama_template,
        jenis_survei=jenis_survei,
        tim_kerja=tim_kerja,
        honor_standar=honor_standar,
        deskripsi=deskripsi
    )
    db.session.add(item)
    db.session.commit()
    flash(f'Template kegiatan {nama_template} ({tim_kerja}) berhasil ditambahkan.', 'success')
    return redirect(url_for('mitra.template'))


@mitra_bp.route('/api/ephemeral-sync', methods=['GET', 'POST'])
@login_required
def ephemeral_sync():
    """Snapshot & auto-restore data Monitoring Mitra agar tidak hilang saat refresh/pindah fitur di Vercel tanpa DB permanen."""
    if request.method == 'GET':
        mitras = [
            {
                'id_sobat': m.id_sobat,
                'nama_lengkap': m.nama_lengkap,
                'kode_kec': m.kode_kec or '',
                'kode_des': m.kode_des or '',
                'no_rekening': m.no_rekening or '',
                'bank': m.bank or '',
                'nik': m.nik or '',
                'email': m.email or '',
                'alamat': m.alamat or '',
                'no_hp': m.no_hp or '',
                'jenis_kelamin': m.jenis_kelamin or 'Laki-laki',
                'desa': m.desa or '',
                'kecamatan': m.kecamatan or 'Banyuwangi',
                'keahlian': m.keahlian or 'Pendataan Lapangan (CAPI)',
                'status_aktif': bool(m.status_aktif),
            }
            for m in Mitra.query.order_by(Mitra.id.asc()).all()
        ]
        kegiatans = [
            {
                'kode_kegiatan': k.kode_kegiatan,
                'id_kegiatan': k.id_kegiatan or '',
                'nama_kegiatan': k.nama_kegiatan,
                'program': k.program or '',
                'aktivitas': k.aktivitas or '',
                'kro': k.kro or '',
                'ro': k.ro or '',
                'komponen': k.komponen or '',
                'subkomponen': k.subkomponen or '',
                'detil': k.detil or '',
                'jenis_detil': k.jenis_detil or 'Honor petugas',
                'rupiah_satuan': k.rupiah_satuan or 0,
                'satuan': k.satuan or 'DOK',
                'nama_pk': k.nama_pk or '',
                'tim_kerja': k.tim_kerja or 'Statistik Distribusi',
                'tahun': k.tahun or 2027,
                'bulan': k.bulan or 'Januari',
                'tanggal_mulai': k.tanggal_mulai.isoformat() if k.tanggal_mulai else '',
                'tanggal_selesai': k.tanggal_selesai.isoformat() if k.tanggal_selesai else '',
                'status': k.status or 'BERJALAN',
            }
            for k in Kegiatan.query.order_by(Kegiatan.id.asc()).all()
        ]
        penugasans = [
            {
                'id_sobat': p.mitra.id_sobat,
                'kode_kegiatan': p.kegiatan.kode_kegiatan,
                'peran': p.peran or 'PPL',
                'jenis_detil': p.jenis_detil or 'Honor petugas',
                'bulan': p.bulan or 'Januari',
                'tahun': p.tahun or 2027,
                'target_dokumen': p.target_dokumen or 10,
                'realisasi_dokumen': p.realisasi_dokumen or 0,
                'honor_total': p.honor_total or 0,
                'status': p.status or 'PROSES',
            }
            for p in PenugasanMitra.query.all() if p.mitra and p.kegiatan
        ]
        evaluasis = [
            {
                'id_sobat': e.mitra.id_sobat,
                'kode_kegiatan': e.penugasan.kegiatan.kode_kegiatan,
                'nilai_kualitas': e.nilai_kualitas or 85,
                'nilai_ketepatan': e.nilai_ketepatan or 85,
                'nilai_kerjasama': e.nilai_kerjasama or 85,
                'catatan': e.catatan or '',
            }
            for e in EvaluasiMitra.query.all() if e.mitra and e.penugasan and e.penugasan.kegiatan
        ]
        return jsonify({
            'ok': True,
            'mitra': mitras,
            'kegiatan': kegiatans,
            'penugasan': penugasans,
            'evaluasi': evaluasis,
        })

    # POST: Restore snapshot idempotently
    payload = request.get_json(silent=True) or {}
    restored_mitra = 0
    restored_kegiatan = 0
    restored_penugasan = 0
    restored_evaluasi = 0

    try:
        for item in payload.get('mitra', []):
            id_sobat = (item.get('id_sobat') or '').strip()
            nama = (item.get('nama_lengkap') or '').strip()
            if not id_sobat or not nama:
                continue
            if not Mitra.query.filter_by(id_sobat=id_sobat).first():
                db.session.add(Mitra(
                    id_sobat=id_sobat,
                    nama_lengkap=nama,
                    kode_kec=item.get('kode_kec') or None,
                    kode_des=item.get('kode_des') or None,
                    no_rekening=item.get('no_rekening') or None,
                    bank=item.get('bank') or None,
                    nik=item.get('nik') or None,
                    email=item.get('email') or None,
                    alamat=item.get('alamat') or None,
                    no_hp=item.get('no_hp') or None,
                    jenis_kelamin=item.get('jenis_kelamin') or 'Laki-laki',
                    desa=item.get('desa') or None,
                    kecamatan=item.get('kecamatan') or 'Banyuwangi',
                    keahlian=item.get('keahlian') or 'Pendataan Lapangan (CAPI)',
                    status_aktif=item.get('status_aktif', True),
                ))
                restored_mitra += 1

        today = datetime.utcnow().date()
        for item in payload.get('kegiatan', []):
            kode = (item.get('kode_kegiatan') or '').strip()
            nama = (item.get('nama_kegiatan') or '').strip()
            if not kode or not nama:
                continue
            if not Kegiatan.query.filter_by(kode_kegiatan=kode).first():
                try:
                    t_mulai = datetime.strptime(item.get('tanggal_mulai', ''), '%Y-%m-%d').date() if item.get('tanggal_mulai') else today
                except ValueError:
                    t_mulai = today
                try:
                    t_selesai = datetime.strptime(item.get('tanggal_selesai', ''), '%Y-%m-%d').date() if item.get('tanggal_selesai') else today + timedelta(days=30)
                except ValueError:
                    t_selesai = today + timedelta(days=30)
                db.session.add(Kegiatan(
                    kode_kegiatan=kode,
                    id_kegiatan=item.get('id_kegiatan') or kode,
                    nama_kegiatan=nama,
                    program=item.get('program') or None,
                    aktivitas=item.get('aktivitas') or None,
                    kro=item.get('kro') or None,
                    ro=item.get('ro') or None,
                    komponen=item.get('komponen') or None,
                    subkomponen=item.get('subkomponen') or None,
                    detil=item.get('detil') or None,
                    jenis_detil=item.get('jenis_detil') or 'Honor petugas',
                    rupiah_satuan=int(item.get('rupiah_satuan') or 0),
                    satuan=item.get('satuan') or 'DOK',
                    nama_pk=item.get('nama_pk') or None,
                    tim_kerja=item.get('tim_kerja') or 'Statistik Distribusi',
                    tahun=int(item.get('tahun') or today.year),
                    bulan=item.get('bulan') or 'Januari',
                    tanggal_mulai=t_mulai,
                    tanggal_selesai=t_selesai,
                    status=item.get('status') or 'BERJALAN',
                    penanggung_jawab_id=current_user.id,
                ))
                restored_kegiatan += 1

        db.session.flush()

        for item in payload.get('penugasan', []):
            m = Mitra.query.filter_by(id_sobat=item.get('id_sobat')).first()
            k = Kegiatan.query.filter_by(kode_kegiatan=item.get('kode_kegiatan')).first()
            if m and k and not PenugasanMitra.query.filter_by(mitra_id=m.id, kegiatan_id=k.id).first():
                db.session.add(PenugasanMitra(
                    mitra_id=m.id,
                    kegiatan_id=k.id,
                    peran=item.get('peran') or 'PPL',
                    jenis_detil=item.get('jenis_detil') or 'Honor petugas',
                    bulan=item.get('bulan') or 'Januari',
                    tahun=int(item.get('tahun') or 2027),
                    target_dokumen=int(item.get('target_dokumen') or 10),
                    realisasi_dokumen=int(item.get('realisasi_dokumen') or 0),
                    honor_total=int(item.get('honor_total') or 0),
                    status=item.get('status') or 'PROSES',
                    created_by=current_user.id,
                ))
                restored_penugasan += 1

        db.session.flush()

        for item in payload.get('evaluasi', []):
            m = Mitra.query.filter_by(id_sobat=item.get('id_sobat')).first()
            k = Kegiatan.query.filter_by(kode_kegiatan=item.get('kode_kegiatan')).first()
            if m and k:
                p = PenugasanMitra.query.filter_by(mitra_id=m.id, kegiatan_id=k.id).first()
                if p and not p.evaluasi:
                    db.session.add(EvaluasiMitra(
                        penugasan_id=p.id,
                        mitra_id=m.id,
                        nilai_kualitas=int(item.get('nilai_kualitas') or 85),
                        nilai_ketepatan=int(item.get('nilai_ketepatan') or 85),
                        nilai_kerjasama=int(item.get('nilai_kerjasama') or 85),
                        catatan=item.get('catatan') or '',
                        evaluator_id=current_user.id,
                    ))
                    restored_evaluasi += 1

        db.session.commit()
        return jsonify({
            'ok': True,
            'restored_mitra': restored_mitra,
            'restored_kegiatan': restored_kegiatan,
            'restored_penugasan': restored_penugasan,
            'restored_evaluasi': restored_evaluasi,
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500

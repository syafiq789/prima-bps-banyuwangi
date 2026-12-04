"""
SUITE PENGUJIAN BLACK BOX TESTING & INTEGRASI SISTEM INFORMASI BPS
Sistem PRIMA & SIMPATIK BPS Kabupaten Banyuwangi

Metode Pengujian: Black Box Testing
Fokus Uji:
1. Autentikasi Pengguna & Role-Based Access Control (RBAC)
2. Fungsionalitas Modul PRIMA (SAKIP / AKIP)
3. Fungsionalitas Modul MONITORING MITRA
4. Fungsionalitas Modul KINERJA PEGAWAI
5. Fungsionalitas Modul TRACKING KEUANGAN
6. Integritas Basis Data & Relasi ORM (SQLAlchemy)
"""

import io
import unittest
from datetime import datetime, date
from backend import create_app
from backend.models import (
    db, User, Mitra, PenugasanMitra, EvaluasiMitra,
    Pegawai, AktivitasPegawai, AkunAnggaran, KomponenAnggaran,
    PengajuanAnggaran, PersetujuanAnggaran, RealisasiAnggaran,
    Kegiatan, Document, DocumentCompleteness
)

class BlackBoxSystemTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = create_app('testing')
        cls.app.config['TESTING'] = True
        cls.app.config['WTF_CSRF_ENABLED'] = False
        cls.client = cls.app.test_client()

    def setUp(self):
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()

    # =========================================================================
    # 1. PENGUJIAN AUTENTIKASI & RBAC (BLACK BOX)
    # =========================================================================
    def test_tc01_unauthenticated_access_redirect(self):
        """TC-01: Akses halaman privat tanpa login harus dialihkan (302) ke login."""
        protected_urls = [
            '/dashboard',
            '/mitra/dashboard',
            '/pegawai/dashboard',
            '/keuangan/dashboard'
        ]
        for url in protected_urls:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302, f"URL {url} harus memblokir akses tanpa login")
            self.assertIn('/auth/login', resp.headers.get('Location', ''))

    def test_tc02_login_valid_admin(self):
        """TC-02: Login dengan kredensial valid harus berhasil masuk."""
        resp = self.client.post('/auth/login', data={
            'username': 'admin',
            'password': 'admin123'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'PRIMA', resp.data)

    def test_tc03_login_invalid_credentials(self):
        """TC-03: Login dengan password salah harus ditolak."""
        self.client.get('/auth/logout') # pastikan sesi logout
        resp = self.client.post('/auth/login', data={
            'email': 'admin',
            'password': 'passwordsalah'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Email / Username atau password yang Anda masukkan salah', resp.data)

    # =========================================================================
    # 2. PENGUJIAN MODUL PRIMA (SAKIP / AKIP)
    # =========================================================================
    def test_tc04_prima_dashboard_and_completeness(self):
        """TC-04: Dashboard PRIMA dan Checklist Kelengkapan Dokumen SAKIP."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        # Akses Dashboard
        resp_dash = self.client.get('/dashboard')
        self.assertEqual(resp_dash.status_code, 200)

        # Akses Kelengkapan SAKIP
        resp_comp = self.client.get('/completeness/checklist')
        self.assertEqual(resp_comp.status_code, 200)
        self.assertIn(b'Kelengkapan', resp_comp.data)

    # =========================================================================
    # 3. PENGUJIAN MODUL MONITORING MITRA
    # =========================================================================
    def test_tc05_mitra_crud_and_assignment(self):
        """TC-05: Tambah Mitra, Buat Penugasan, dan Perbarui Progres Dokumen."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        # Tambah Mitra Baru
        unique_sobat = f"BB_{int(datetime.utcnow().timestamp())}"
        resp_add = self.client.post('/mitra/database/create', data={
            'id_sobat': unique_sobat,
            'nama_lengkap': 'Mitra Uji Blackbox',
            'kecamatan': 'Banyuwangi',
            'no_hp': '081999888777',
            'email': 'mitra.uji@bps.go.id',
            'keahlian': 'Pendataan Lapangan (CAPI)'
        }, follow_redirects=True)
        self.assertEqual(resp_add.status_code, 200)

        created_mitra = Mitra.query.filter_by(id_sobat=unique_sobat).first()
        self.assertIsNotNone(created_mitra)

        # Buat Penugasan
        kegiatan = Kegiatan.query.first()
        if not kegiatan:
            kegiatan = Kegiatan(
                kode_kegiatan='UJI-BB-01', 
                nama_kegiatan='Survei Uji Black Box', 
                tahun=2025,
                tanggal_mulai=date(2025, 1, 1),
                tanggal_selesai=date(2025, 12, 31)
            )
            db.session.add(kegiatan)
            db.session.commit()

        resp_assign = self.client.post('/mitra/penugasan/create', data={
            'mitra_id': created_mitra.id,
            'kegiatan_id': kegiatan.id,
            'peran': 'PPL',
            'target_dokumen': 30,
            'honor_total': 3000000
        }, follow_redirects=True)
        self.assertEqual(resp_assign.status_code, 200)

        penugasan = PenugasanMitra.query.filter_by(mitra_id=created_mitra.id).first()
        self.assertIsNotNone(penugasan)

        # Update Progres Dokumen Lapangan
        resp_prog = self.client.post(f'/mitra/penugasan/{penugasan.id}/update-progress', data={
            'realisasi_dokumen': 30
        }, follow_redirects=True)
        self.assertEqual(resp_prog.status_code, 200)

        # Verifikasi status otomatis SELESAI jika mencapai target
        penugasan_updated = PenugasanMitra.query.get(penugasan.id)
        self.assertEqual(penugasan_updated.status, 'SELESAI')
        self.assertEqual(penugasan_updated.progres_persen, 100)

    # =========================================================================
    # 4. PENGUJIAN MODUL KINERJA PEGAWAI
    # =========================================================================
    def test_tc06_pegawai_activity_and_monitoring(self):
        """TC-06: Pencatatan Aktivitas Pegawai dan Pembaruan Progres Kerja."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        pegawai = Pegawai.query.first()
        if not pegawai:
            pegawai = Pegawai(nip='199001012020011001', nama_lengkap='Pegawai Uji Blackbox', jabatan='Statistisi', tim_kerja='Tim Sosial')
            db.session.add(pegawai)
            db.session.commit()

        # Catat Aktivitas Baru
        resp_act = self.client.post('/pegawai/aktivitas/create', data={
            'pegawai_id': pegawai.id,
            'judul_aktivitas': 'Uji Validasi Data Sensus BPS',
            'deskripsi': 'Pemeriksaan konsistensi dokumen',
            'tanggal_mulai': '2025-03-01',
            'tanggal_selesai': '2025-03-10',
            'persentase_selesai': 40
        }, follow_redirects=True)
        self.assertEqual(resp_act.status_code, 200)

        act = AktivitasPegawai.query.filter_by(judul_aktivitas='Uji Validasi Data Sensus BPS').first()
        self.assertIsNotNone(act)
        self.assertEqual(act.status, 'PROSES')

        # Update Capaian Progres Menjadi 100%
        resp_up = self.client.post(f'/pegawai/aktivitas/{act.id}/update-progress', data={
            'persentase_selesai': 100
        }, follow_redirects=True)
        self.assertEqual(resp_up.status_code, 200)

        act_updated = AktivitasPegawai.query.get(act.id)
        self.assertEqual(act_updated.status, 'SELESAI')

    # =========================================================================
    # 5. PENGUJIAN MODUL TRACKING KEUANGAN
    # =========================================================================
    def test_tc07_keuangan_pengajuan_dan_persetujuan_ppk(self):
        """TC-07: Alur Usulan Pengajuan Anggaran, Persetujuan PPK, dan Realisasi SP2D."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        akun = AkunAnggaran.query.first()
        if not akun:
            akun = AkunAnggaran(kode_akun='521213', nama_akun='Belanja Honor Uji', kategori='HONOR', pagu_awal=100000000)
            db.session.add(akun)
            db.session.commit()

        kegiatan = Kegiatan.query.first()
        if not kegiatan:
            kegiatan = Kegiatan(
                kode_kegiatan='UJI-BB-01', 
                nama_kegiatan='Survei Uji Black Box', 
                tahun=2025,
                tanggal_mulai=date(2025, 1, 1),
                tanggal_selesai=date(2025, 12, 31)
            )
            db.session.add(kegiatan)
            db.session.commit()

        komponen = KomponenAnggaran.query.first()
        if not komponen:
            komponen = KomponenAnggaran(kode_komponen='051', nama_komponen='Komponen Uji', akun_id=akun.id, kegiatan_id=kegiatan.id, pagu_komponen=50000000)
            db.session.add(komponen)
            db.session.commit()

        # 1. Ajukan Anggaran (Dengan Fitur Volume & Akun BPS Tim Pengelola)
        resp_aju = self.client.post('/keuangan/pengajuan/create', data={
            'judul_pengajuan': 'Pengajuan Biaya Operasional Pengujian Blackbox',
            'akun_id': akun.id,
            'komponen_id': komponen.id,
            'kegiatan_id': kegiatan.id,
            'volume_kegiatan': 10,
            'satuan_volume': 'Orang / Bulan (O-B)',
            'tarif_satuan': 400000,
            'is_akun_bps': '1',
            'peran_tim': 'Ketua Tim Kerja',
            'honor_pengelola': 1000000,
            'jumlah_diajukan': 5000000, # 10 * 400k + 1jt
            'keterangan': 'Dokumen lampiran lengkap'
        }, follow_redirects=True)
        self.assertEqual(resp_aju.status_code, 200)

        pengajuan = PengajuanAnggaran.query.filter_by(judul_pengajuan='Pengajuan Biaya Operasional Pengujian Blackbox').first()
        self.assertIsNotNone(pengajuan)
        self.assertEqual(pengajuan.status, 'MENUNGGU')
        self.assertTrue(pengajuan.is_akun_bps)
        self.assertEqual(pengajuan.volume_kegiatan, 10)
        self.assertEqual(pengajuan.honor_pengelola, 1000000)

        # 2. Persetujuan oleh PPK (DISETUJUI)
        resp_acc = self.client.post('/keuangan/persetujuan/action', data={
            'pengajuan_id': pengajuan.id,
            'status': 'DISETUJUI',
            'catatan': 'Disetujui untuk diproses SP2D'
        }, follow_redirects=True)
        self.assertEqual(resp_acc.status_code, 200)

        pengajuan_acc = PengajuanAnggaran.query.get(pengajuan.id)
        self.assertEqual(pengajuan_acc.status, 'DISETUJUI')

        # 3. Pencatatan Realisasi SP2D
        sp2d_nomor = f"SP2D-UJI-{int(datetime.utcnow().timestamp())}"
        resp_real = self.client.post('/keuangan/realisasi/create', data={
            'pengajuan_id': pengajuan.id,
            'nomor_spm_sp2d': sp2d_nomor,
            'jumlah_realisasi': 5000000,
            'keterangan': 'Dana ditransfer via KPPN'
        }, follow_redirects=True)
        self.assertEqual(resp_real.status_code, 200)

        realisasi = RealisasiAnggaran.query.filter_by(nomor_sp2d=sp2d_nomor).first()
        self.assertIsNotNone(realisasi)
        self.assertEqual(realisasi.jumlah_realisasi, 5000000)

    # =========================================================================
    # 6. PENGUJIAN INTEGRITAS SELURUH ENDPOINT DASHBOARD & REKAP (HTTP 200)
    # =========================================================================
    def test_tc08_all_navigation_routes_200(self):
        """TC-08: Seluruh rute navigasi modul SIMPATIK dan PRIMA harus mengembalikan 200."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        endpoints = [
            '/',
            '/dashboard',
            '/mitra/dashboard',
            '/mitra/database',
            '/mitra/penugasan',
            '/mitra/monitoring',
            '/mitra/evaluasi',
            '/mitra/rekapitulasi',
            '/mitra/template',
            '/pegawai/dashboard',
            '/pegawai/database',
            '/pegawai/aktivitas',
            '/pegawai/monitoring',
            '/pegawai/rekapitulasi',
            '/keuangan/dashboard',
            '/keuangan/akun',
            '/keuangan/komponen',
            '/keuangan/pengajuan',
            '/keuangan/persetujuan',
            '/keuangan/realisasi',
            '/keuangan/rekapitulasi',
        ]
        for ep in endpoints:
            res = self.client.get(ep, follow_redirects=True)
            self.assertEqual(res.status_code, 200, f"Endpoint {ep} gagal mengembalikan HTTP 200")

    def test_tc09_mitra_search_tabs_and_templates(self):
        """TC-09: Pengujian 3 Tab Search (Tahun, Bulan, Kegiatan), Filter Tim Kerja, dan Template Master Mitra."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        # 1. Unduh Template Master Data Mitra (Format Excel BPS)
        res_tpl = self.client.get('/mitra/database/template-download')
        self.assertEqual(res_tpl.status_code, 200)
        self.assertIn(b'No,ID Sobat,Nama Lengkap,KodeKec,KodeDes,No.Rekening,Bank,NIK', res_tpl.data)

        # 2. Impor Data Mitra melalui Templat CSV
        unique_sobat_csv = f"SOBAT_CSV_{int(datetime.utcnow().timestamp())}"
        csv_content = f"id_sobat,nama,email,alamat,nomor_hp,jenis_kelamin,desa,kecamatan\n{unique_sobat_csv},Mitra Templat CSV,mitra.csv@bps.go.id,Jl. Rogojampi Indah,081234567899,Laki-laki,Rogojampi,Rogojampi\n"
        import io
        csv_file = (io.BytesIO(csv_content.encode('utf-8')), 'template_mitra.csv')
        res_import = self.client.post('/mitra/database/import', data={'file': csv_file}, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(res_import.status_code, 200)

        imported_mitra = Mitra.query.filter_by(id_sobat=unique_sobat_csv).first()
        self.assertIsNotNone(imported_mitra)
        self.assertEqual(imported_mitra.desa, 'Rogojampi')
        self.assertEqual(imported_mitra.jenis_kelamin, 'Laki-laki')

        # 3. Buat Kegiatan Sensus/Survei dengan Tim Kerja BPS (Distribusi, Neraca, Produksi, PLS)
        keg_kode = f"SRV-PLS-{int(datetime.utcnow().timestamp())}"
        res_keg = self.client.post('/mitra/monitoring/create', data={
            'kode_kegiatan': keg_kode,
            'nama_kegiatan': 'Survei Khusus PLS Banyuwangi',
            'tim_kerja': 'Tim PLS',
            'tahun': 2025,
            'bulan': '06',
            'tanggal_mulai': '2025-06-01',
            'tanggal_selesai': '2025-06-30'
        }, follow_redirects=True)
        self.assertEqual(res_keg.status_code, 200)

        created_keg = Kegiatan.query.filter_by(kode_kegiatan=keg_kode).first()
        self.assertIsNotNone(created_keg)
        self.assertEqual(created_keg.tim_kerja, 'Tim PLS')

        # 4. Uji 3 Tab Search pada Monitoring Mitra (Tahun, Bulan, Kegiatan) + Tim Kerja
        res_search_tab = self.client.get(f'/mitra/monitoring?tim=Tim+PLS&tahun=2025&bulan=06&kegiatan=PLS')
        self.assertEqual(res_search_tab.status_code, 200)
        self.assertIn(b'Survei Khusus PLS Banyuwangi', res_search_tab.data)

        # 5. Uji Template Kegiatan dengan Tim Kerja
        res_tpl_keg = self.client.get('/mitra/template?tim=Tim+PLS')
        self.assertEqual(res_tpl_keg.status_code, 200)

        # 6. Uji Filter Database Mitra berdasarkan Tahun, Bulan, dan Kegiatan
        # Buat penugasan mitra ke kegiatan PLS tersebut
        penugasan_test = PenugasanMitra(
            mitra_id=imported_mitra.id,
            kegiatan_id=created_keg.id,
            peran='PPL',
            target_dokumen=25,
            honor_total=2500000,
            created_by=user.id
        )
        db.session.add(penugasan_test)
        db.session.commit()

        # Uji filter tahun
        res_db_tahun = self.client.get('/mitra/database?tahun=2025')
        self.assertEqual(res_db_tahun.status_code, 200)
        self.assertIn(b'Mitra Templat CSV', res_db_tahun.data)

        # Uji filter bulan
        res_db_bulan = self.client.get('/mitra/database?bulan=06')
        self.assertEqual(res_db_bulan.status_code, 200)
        self.assertIn(b'Mitra Templat CSV', res_db_bulan.data)

        # Uji filter kegiatan
        res_db_keg = self.client.get('/mitra/database?kegiatan=PLS')
        self.assertEqual(res_db_keg.status_code, 200)
        self.assertIn(b'Mitra Templat CSV', res_db_keg.data)

        # Uji filter gabungan (tahun, bulan, kegiatan)
        res_db_all = self.client.get('/mitra/database?tahun=2025&bulan=06&kegiatan=PLS')
        self.assertEqual(res_db_all.status_code, 200)
        self.assertIn(b'Mitra Templat CSV', res_db_all.data)

        # Clean up data uji
        db.session.delete(penugasan_test)
        db.session.delete(imported_mitra)
        db.session.delete(created_keg)
        db.session.commit()

    def test_template_and_upload_kegiatan_csv(self):
        """Uji fitur Template & Upload Kegiatan: Unduh template dan unggah CSV langsung tampil otomatis."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        # 1. Unduh template CSV Kegiatan (Format Excel SBU BPS)
        res_dl = self.client.get('/mitra/template/download-kegiatan')
        self.assertEqual(res_dl.status_code, 200)
        self.assertIn(b'No,Program,Aktivitas,KRO,RO,Komponen,SubKomponen,Detil,Jenis Detil,Rupiah,Satuan,Kegiatan,Nama Tim,Nama PK,ID Kegiatan', res_dl.data)
        self.assertIn(b'Survei Harga Perdagangan Besar', res_dl.data)

        # 2. Unggah berkas CSV Kegiatan (tanpa kode_kegiatan)
        unique_nama = f"Survei Otomatis Unggah Template {int(datetime.utcnow().timestamp())}"
        csv_data = f"nama_kegiatan,tim_kerja,tahun,bulan,tanggal_mulai,tanggal_selesai\n{unique_nama},Tim Produksi,2025,05,2025-05-01,2025-05-31\n"
        data = {
            'file': (io.BytesIO(csv_data.encode('utf-8')), 'kegiatan_test.csv')
        }
        res_up = self.client.post('/mitra/template/upload-kegiatan', data=data, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(res_up.status_code, 200)
        self.assertIn(b'Unggah template berhasil!', res_up.data)
        self.assertIn(unique_nama.encode('utf-8'), res_up.data)

        # 3. Verifikasi data tersimpan di database
        keg_saved = Kegiatan.query.filter_by(nama_kegiatan=unique_nama).first()
        self.assertIsNotNone(keg_saved)
        self.assertEqual(keg_saved.tim_kerja, 'Tim Produksi')

        # Bersihkan data uji
        db.session.delete(keg_saved)
        db.session.commit()

    def test_tc11_excel_templates_pendapatan_and_sbml(self):
        """TC-11: Uji Template Excel 3 Sheet (Kegiatan SBU, Mitra, Penugasan), Monitoring Pendapatan & Indikator SBML."""
        with self.client.session_transaction() as sess:
            user = User.query.filter_by(role='admin').first()
            sess['_user_id'] = str(user.id)
            sess['_fresh'] = True

        # 1. Unduh template Excel (.xlsx) dan CSV Penugasan
        res_xlsx = self.client.get('/mitra/template/download-kegiatan?format=xlsx')
        self.assertEqual(res_xlsx.status_code, 200)
        self.assertIn('spreadsheetml', res_xlsx.headers.get('Content-Type', ''))

        res_pen_dl = self.client.get('/mitra/template/download-penugasan')
        self.assertEqual(res_pen_dl.status_code, 200)
        self.assertIn(b'No,Nama Tim,Kegiatan,ID mitra,Nama Mitra,Jenis Detil,Volume,Bulan,Tahun', res_pen_dl.data)

        # 2. Upload Kegiatan format Excel SBU (dengan kolom Rupah/Rupiah & Satuan)
        ts = int(datetime.utcnow().timestamp())
        keg_nama = f"Petugas Pengolahan SUPAS Uji {ts}"
        keg_csv = (
            "No,Program,Aktivitas,KRO,RO,Komponen,SubKomponen,Detil,Jenis Detil,Rupah,Satuan,Kegiatan,Nama Tim,Nama PK,ID Kegiatan\n"
            f"1,054.01.GG,2903,BMA,009,005,A,521213,Honor petugas,1000000,DOK,{keg_nama},Statistik Sosial,,2903.BMA.009.005.A.521213\n"
        )
        res_up_keg = self.client.post(
            '/mitra/template/upload-kegiatan',
            data={'file': (io.BytesIO(keg_csv.encode('utf-8')), 'keg_sbu.csv')},
            content_type='multipart/form-data',
            follow_redirects=True
        )
        self.assertEqual(res_up_keg.status_code, 200)
        keg_obj = Kegiatan.query.filter_by(nama_kegiatan=keg_nama).first()
        self.assertIsNotNone(keg_obj)
        self.assertEqual(keg_obj.rupiah_satuan, 1000000)
        self.assertEqual(keg_obj.satuan, 'DOK')
        self.assertEqual(keg_obj.tim_kerja, 'Statistik Sosial')

        # 3. Upload Mitra format Excel (ID Sobat kosong -> auto-generated)
        mitra_nama = f"Aan Irawan Uji {ts}"
        mitra_csv = (
            "No,ID Sobat,Nama Lengkap,KodeKec,KodeDes,No.Rekening,Bank,NIK\n"
            f"1,,{mitra_nama},010,001,000701012345530,BRI,3510011201900001\n"
        )
        res_up_m = self.client.post(
            '/mitra/template/upload-mitra',
            data={'file': (io.BytesIO(mitra_csv.encode('utf-8')), 'mitra_excel.csv')},
            content_type='multipart/form-data',
            follow_redirects=True
        )
        self.assertEqual(res_up_m.status_code, 200)
        mitra_obj = Mitra.query.filter_by(nama_lengkap=mitra_nama).first()
        self.assertIsNotNone(mitra_obj)
        self.assertEqual(mitra_obj.bank, 'BRI')
        self.assertEqual(mitra_obj.kode_kec, '010')

        # 4. Upload Penugasan (Volume 4 x Rp 1.000.000 = Rp 4.000.000 -> Melebihi SBML 3.500.000)
        pen_csv = (
            "No,Nama Tim,Kegiatan,ID mitra,Nama Mitra,Jenis Detil,Volume,Bulan,Tahun\n"
            f"1,Statistik Sosial,{keg_nama},,{mitra_nama},Honor petugas,4,Januari,2027\n"
        )
        res_up_p = self.client.post(
            '/mitra/template/upload-penugasan',
            data={'file': (io.BytesIO(pen_csv.encode('utf-8')), 'penugasan_excel.csv')},
            content_type='multipart/form-data',
            follow_redirects=True
        )
        self.assertEqual(res_up_p.status_code, 200)
        pen_obj = PenugasanMitra.query.filter_by(mitra_id=mitra_obj.id, kegiatan_id=keg_obj.id).first()
        self.assertIsNotNone(pen_obj)
        self.assertEqual(pen_obj.honor_total, 4000000)
        self.assertEqual(pen_obj.bulan, 'Januari')
        self.assertEqual(pen_obj.tahun, 2027)

        # 5. Verifikasi Monitoring Pendapatan Mitra & Indikator SBML di /mitra/rekapitulasi
        res_rekap = self.client.get('/mitra/rekapitulasi?tahun=2027&bulan=Januari&sbml_limit=3500000')
        self.assertEqual(res_rekap.status_code, 200)
        self.assertIn(b'Monitoring Pendapatan Mitra', res_rekap.data)
        self.assertIn(b'Monitoring Indikator Mitra Melebihi SBML', res_rekap.data)
        self.assertIn(mitra_nama.encode('utf-8'), res_rekap.data)
        self.assertIn(b'4.000.000', res_rekap.data)

        # Bersihkan data uji
        db.session.delete(pen_obj)
        db.session.delete(mitra_obj)
        db.session.delete(keg_obj)
        db.session.commit()

if __name__ == '__main__':
    unittest.main()

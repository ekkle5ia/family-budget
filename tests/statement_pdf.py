"""Build a synthetic BCA 'Rekening Tahapan' statement PDF for tests (same layout, made-up data)."""
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

H = A4[1]


def make_statement(path, pages, period="NOVEMBER 2026", account="7100000001", summary=None, password=None):
    """pages: list of pages; each page a list of rows (date, [type lines], [detail lines], amount, is_debit).
    summary: (debit_total_str, debit_count) or None."""
    kw = {}
    if password:
        from reportlab.lib.pdfencrypt import StandardEncryption
        kw["encrypt"] = StandardEncryption(password, canModify=0)
    c = canvas.Canvas(str(path), pagesize=A4, **kw)

    def text(x, top, s, size=7.5, right=False):
        c.setFont("Helvetica", size)
        (c.drawRightString if right else c.drawString)(x, H - top - size, s)

    for n, rows in enumerate(pages, 1):
        text(30, 105, "FAMILY MEMBER")
        text(320, 105, "NO. REKENING   :   " + account)
        text(320, 125, f"HALAMAN   :   {n} / {len(pages)}")
        text(320, 145, "PERIODE   :   " + period)
        text(320, 165, "MATA UANG   :   IDR")
        for x, word in ((33, "TANGGAL"), (164, "KETERANGAN"), (308, "CBG"), (380, "MUTASI"), (501, "SALDO")):
            text(x, 240, word, 8)
        top = 261
        for date, types, details, amount, debit in rows:
            text(45, top, date)
            for k, t in enumerate(types):
                text(89, top + 12 * k, t)
            for k, d in enumerate(details):
                text(194, top + 12 * k, d)
            if amount:
                text(435, top, amount, right=True)
                if debit:
                    text(442, top, "DB")
            top += 12 * max(len(types), len(details), 1) + 4
        if n < len(pages):
            text(400, 800, "Bersambung ke halaman berikut")
        elif summary:
            total, count = summary
            text(208, top + 30, "SALDO AWAL   :")
            text(300, top + 30, "1,000,000.00")
            text(208, top + 42, "MUTASI CR   :")
            text(300, top + 42, "10,000,000.00")
            text(420, top + 42, "1")
            text(208, top + 54, "MUTASI DB   :")
            text(300, top + 54, total)
            text(420, top + 54, str(count))
        c.showPage()
    c.save()
    return path


# A small statement covering every row type the parser knows.
SAMPLE_PAGES = [
    [
        ("01/11", ["SALDO AWAL"], [], "", False),
        ("01/11", ["TRSF E-BANKING DB"], ["0111/FTFVA/WS95271", "80777/TOKOPEDIA", "-", "-", "080000000000"], "110,300.00", True),
        ("02/11", ["BI-FAST DB"], ["BIF TRANSFER KE", "002", "HOUSEHOLD HELPER", "MyBCA"], "7,300,000.00", True),
        ("02/11", ["BI-FAST DB"], ["BIF BIAYA TXN KE", "002", "HOUSEHOLD HELPER", "MyBCA"], "2,500.00", True),
        ("02/11", ["TRANSAKSI DEBIT"], ["TGL: 02/11", "QR 008", "00000.00THAI STREE"], "371,305.00", True),
        ("02/11", ["TARIKAN ATM"], ["02/11", "9080000000000"], "1,000,000.00", True),
    ],
    [
        ("03/11", ["BIAYA ADM"], [], "20,000.00", True),
        ("04/11", ["TRSF E-BANKING DB", "TANGGAL :03/11"], ["0311/FTSCY/WS95271", "100000.00", "Nov rent", "SOME LANDLORD"], "100,000.00", True),
        ("05/11", ["KARTU DEBIT"], ["SUSHIRO MOI", "5260000000000000"], "107,415.00", True),
        ("05/11", ["TRSF E-BANKING CR"], ["0511/FTSCY/WS95031", "5656000.00", "SOMEONE PAYING US"], "5,656,000.00", False),
        ("06/11", ["FLAZZ BCA"], ["TOPUP080000000000", "0145000000000000", "001746716 715998"], "200,000.00", True),
        ("07/11", ["TRANSAKSI DEBIT", "TANGGAL :06/11"], ["TGL: 06/11", "QR 002", "00000.000210 HERO,"], "1,008,654.00", True),
        ("24/11", ["DB DEBIT DOMESTIK"], ["TRN DEBIT DOM 002", "RS BRAWIJAYA ANTAS"], "130,000.00", True),
        ("26/11", ["SWITCHING DB"], ["KE 009", "BSSKLSMAIN-Keir Ta", "/MYBCA 95271"], "850,000.00", True),
        ("26/11", ["SWITCHING DB"], ["TRANSFER KE 009", "BSSKLSMAIN-Keir Ta", "/MYBCA 95271"], "6,500.00", True),
        ("28/11", ["TRANSAKSI DEBIT"], ["TGL: 28/11", "QR 899", "00000.00VaultAutoM"], "224,000.00", True),
    ],
]
SAMPLE_DEBITS = [110_300, 7_300_000, 2_500, 371_305, 1_000_000, 20_000, 100_000, 107_415, 200_000,
                 1_008_654, 130_000, 850_000, 6_500, 224_000]
SAMPLE_SUMMARY = (f"{sum(SAMPLE_DEBITS):,}.00", len(SAMPLE_DEBITS))

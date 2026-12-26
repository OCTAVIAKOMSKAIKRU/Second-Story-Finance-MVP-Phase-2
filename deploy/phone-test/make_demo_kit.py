"""Writes the phone-test and demo files into a folder: an ABSA-format statement with made-up amounts and real South
African store names (one line deliberately misprinted), the same month without the misprint, and a Woolworths slip
that matches its grocery line. Not real data; the files are made again whenever needed and never committed.

Usage, from the repository root (needs reportlab and Pillow, which the app does not use):
    python deploy/phone-test/make_demo_kit.py <folder>
"""
import sys
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from PIL import Image, ImageDraw, ImageFont

import os
out = sys.argv[1]
os.makedirs(out, exist_ok=True)
rows = [("01/10/2026", "SALARY PAYROLL", 21500.00),
        ("02/10/2026", "RENT PAYMENT", -7200.00),
        ("03/10/2026", "CHECKERS HYPER", -486.35),
        ("05/10/2026", "UBER TRIP", -64.00),
        ("07/10/2026", "TRANSFER TO SAVINGS OWN ACCOUNT", -1500.00),
        ("09/10/2026", "CLICKS PHARMACY", -132.90),
        ("12/10/2026", "ENGEN GARAGE", -650.00),
        ("15/10/2026", "PICK N PAY", -273.15),
        ("18/10/2026", "CHECKERS SIXTY60", -89.50),
        ("20/10/2026", "DSTV SUBSCRIPTION", -399.00),
        ("21/10/2026", "MONTHLY ACCOUNT FEE", -69.00),
        ("25/10/2026", "WOOLWORTHS FOOD", -412.75),
        ("27/10/2026", "NANDOS", -186.50),
        ("28/10/2026", "VODACOM AIRTIME", -99.00)]

def money(v):
    s = f"{abs(v):,.2f}".replace(",", " ")
    return s + ("-" if v < 0 else "")

def statement(path, misprint=None):
    """misprint: (row number, printed amount) - the balance moves by the true amount, the printed one is wrong."""
    global c, y
    c = canvas.Canvas(path, pagesize=A4); y = 800
    line("DEMO STATEMENT - made-up amounts, not a real account", 11)
    line("Date Transaction Description Amount Balance")
    bal = 3000.00
    line(f"01/10/2026 Bal Brought Forward {money(bal)}")
    for n, (d, desc, amt) in enumerate(rows):
        bal = round(bal + amt, 2)
        shown = misprint[1] if misprint and misprint[0] == n else amt
        line(f"{d} {desc} {money(shown)} {money(bal)}")
    c.save()
    return bal

c = None; y = 800
def line(t, size=9):
    global y
    c.setFont("Helvetica", size); c.drawString(40, y, t); y -= 16
bal = statement(f"{out}/statement_oct2026_clean.pdf")
statement(f"{out}/statement_oct2026.pdf", misprint=(8, -98.50))   # Checkers Sixty60: R 89.50 true, printed R 98.50

# Woolworths slip for the 25 Oct grocery line: R 412.75
W, H = 520, 860
img = Image.new("RGB", (W, H), "white"); d = ImageDraw.Draw(img)
def font(sz):
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"):
        try: return ImageFont.truetype(f, sz)
        except OSError: pass
    return ImageFont.load_default()
f, b = font(20), font(26)
yy = 30
def t(s, fnt=f, gap=34):
    global yy
    w = d.textlength(s, font=fnt); d.text(((W - w) / 2, yy), s, fill="black", font=fnt); yy += gap
t("WOOLWORTHS FOOD", b, 40)
t("Tax invoice")
t("25/10/2026  10:42")
t("-" * 34)
items = [("Full cream milk 2L", 36.99), ("Free range eggs 18", 84.99), ("Wholewheat bread", 24.99), ("Chicken fillets 1kg", 139.99), ("Rooibos tea 80s", 52.99), ("Bananas 1kg", 29.99), ("Plain yoghurt 1kg", 42.81)]
for name, p in items:
    d.text((40, yy), name, fill="black", font=f); s = f"{p:.2f}"; d.text((W - 40 - d.textlength(s, font=f), yy), s, fill="black", font=f); yy += 32
t("-" * 34)
d.text((40, yy), "TOTAL", fill="black", font=b); s = "R 412.75"; d.text((W - 40 - d.textlength(s, font=b), yy), s, fill="black", font=b); yy += 46
t("PAID: CARD")
t("Demo slip - not a real purchase", font(16))
img.save(f"{out}/woolworths_receipt.png")
assert abs(sum(p for _, p in items) - 412.75) < 1e-6, sum(p for _, p in items)
print("closing balance", bal)

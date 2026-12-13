"""Made-up document pictures for tests and the memory measurement. Every value is invented."""
import io

from PIL import Image, ImageDraw, ImageFont
from stdnum import verhoeff

AADHAAR = "23456789012" + verhoeff.calc_check_digit("23456789012")


def _png(im):
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def aadhaar():
    im = Image.new("RGB", (1000, 640), "white")
    d = ImageDraw.Draw(im)
    big, mid = ImageFont.load_default(size=52), ImageFont.load_default(size=34)
    d.text((30, 20), "Government of India", fill="black", font=mid)
    d.text((30, 150), "Ramesh Kumar", fill="black", font=mid)
    d.text((30, 220), "DOB: 01/02/1990", fill="black", font=mid)
    d.text((30, 290), "MALE", fill="black", font=mid)
    d.text((30, 430), f"{AADHAAR[:4]} {AADHAAR[4:8]} {AADHAAR[8:]}", fill="black", font=big)
    return _png(im)


def form():
    """A page with the 16 ruled lines of the bio-data form and some text on each."""
    im = Image.new("RGB", (1240, 1754), "white")
    d = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=36)
    for i in range(16):
        y = 220 + i * 90
        d.line([(370, y), (1200, y)], fill="black", width=2)
        d.text((390, y - 48), f"value number {i + 1}", fill=(20, 40, 160), font=font)
    return _png(im)


def register(month=11, year=2026):
    """A made-up register page: one ruled row per day with date, In, Out; day 3 runs past midnight and has no
    second shift, day 5 has one, day 8 is blank."""
    im = Image.new("RGB", (1125, 2000), "white")
    d = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=32)
    d.text((420, 150), "Test Worker (Store)", fill="black", font=font)
    for day in range(1, 31):
        y = 280 + (day - 1) * 52
        d.line([(60, y + 44), (1080, y + 44)], fill=(150, 150, 150), width=1)
        d.text((100, y), f"{day:02d}/{month:02d}/{year % 100}", fill=(20, 30, 90), font=font)
        if day == 8:
            d.text((430, y), "-", fill="black", font=font)
            d.text((560, y), "-", fill="black", font=font)
            continue
        d.text((390, y), "0820", fill=(20, 30, 90), font=font)
        d.text((530, y), "0130" if day == 3 else "1730", fill=(20, 30, 90), font=font)
        if day == 5:
            d.text((670, y), "1930 To 0500", fill=(20, 30, 90), font=font)
    return _png(im)

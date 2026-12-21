"""Al-Arifeen (alarifeen.org/books/): one page listing the Urdu books of Sultan Bahoo (in Said Ameer
Khan Niazi's translation), Hadrat Sultan Ahmad Ali and others, each with a PDF on alfaqr.net.

The page gives Roman titles only, so known books get their Urdu names from BOOKS below (keyed by the
PDF file name). A PDF added to the page later is still picked up, with its Roman name."""
import html
import re

from .common import get

PAGE = "https://alarifeen.org/books/"
BAHOO = "سلطان باہو"
AHMAD_ALI = "حضرت سلطان احمد علی"
NIAZI = "سید امیر خان نیازی"

# PDF file name (lower case, no .pdf) -> (Urdu title, author, fann)
BOOKS = {
    "kaleeda-ul-toheed-kalan(u)-s": ("کلید التوحید (کلاں)", BAHOO, "tasawwuf"),
    "noor-ul-huda(u)-s": ("نور الہدیٰ (کلاں)", BAHOO, "tasawwuf"),
    "shams-ul-arifeen-s": ("شمس العارفین", BAHOO, "tasawwuf"),
    "ain-ul-faqr(u)-s": ("عین الفقر", BAHOO, "tasawwuf"),
    "aql-e-bedar(u)-s": ("عقلِ بیدار", BAHOO, "tasawwuf"),
    "mehk-ul-faqar(u)-s": ("محک الفقر (کلاں)", BAHOO, "tasawwuf"),
    "asrar-ul-qadri": ("اسرارِ قادری", BAHOO, "tasawwuf"),
    "sirat-us-saliheen-s": ("Sirat-us-Saliheen", BAHOO, "tasawwuf"),
    "abyat-e-bahoo": ("ابیاتِ باہو", BAHOO, "naat"),
    "khanki-nizam": ("خانقاہی نظام", AHMAD_ALI, "tasawwuf"),
    "qalb-o-nazar-ka-inqalab": ("قلب و نظر کا انقلاب", AHMAD_ALI, "tasawwuf"),
    "nazria-e-toheed": ("نظریۂ توحید", AHMAD_ALI, "aqaid"),
    "mata-e-mustafa": ("متاعِ مصطفیٰ", AHMAD_ALI, "tasawwuf"),
    "quaid_e_azam_ka_nasb_ul_ain": ("قائد اعظم کا نصب العین", AHMAD_ALI, "tareekh"),
    "sultan-ul-faqr": ("سلطان الفقر کی نظریاتی میراث", AHMAD_ALI, "tasawwuf"),
    "feraib_khorda": ("فریب خوردہ", AHMAD_ALI, "tasawwuf"),
    "chambay_de_booti-s": ("چنبے دی بوٹی (اسم اللہ ذات)", AHMAD_ALI, "tasawwuf"),
    "sahib-e-lolak": ("صاحبِ لولاک", "طارق اسماعیل ساگر", "seerah"),
    "insaniat-ore-takmel-e-insaniat": ("انسانیت اور تکمیلِ انسانیت", NIAZI, "tasawwuf"),
    "bay-sood-ibadet": ("بے سود عبادت", NIAZI, "tasawwuf"),
    "islam-e-kamil": ("اسلامِ کامل", NIAZI, "tasawwuf"),
    "tafheem-ul-kalam": ("تفہیم الکلام", NIAZI, "tasawwuf"),
}


def harvest():
    page = get(PAGE)
    pdfs = list(dict.fromkeys(html.unescape(u) for u in re.findall(r'href="([^"]+\.pdf)"', page, re.I)))
    print(f"  alarifeen: {len(pdfs)} PDF links")
    out = []
    for pdf in pdfs:
        stem = pdf.rsplit("/", 1)[-1][:-4]
        key = stem.lower()
        title, author, fann = BOOKS.get(key, (re.sub(r"[-_]+", " ", stem).strip(), "", ""))
        out.append({
            "id": "alarifeen:" + key[:80],
            "title": title,
            "alt_title": re.sub(r"[-_]+", " ", stem),
            "author": author,
            "genre": "",
            "description": "",
            "fann": fann,
            "fann_hint": "tasawwuf",
            "cover": "",
            "page": PAGE,
            "pdf": pdf,
            "reader": pdf,
            "lang": "ur",
            "year": "",
        })
    return out

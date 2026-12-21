"""Classification helpers: fann (subject) detection, text normalisation, work keys."""
import re
import unicodedata

# Order matters: the first matching fann wins. Keywords are matched against
# the normalised title + subjects (Urdu, Arabic, English).
FANN_RULES = [
    ("fatawa",     "فتاویٰ",       ["فتاوی", "فتاوى", "فتوی", "فتوى", "fatawa", "fatwa", "fatawi", "fatawah", "کفایت المفتی", "kifayat ul mufti", "फतावा", "फतवा", "फ़तावा"]),
    ("sharh_hadith","شروحِ حدیث",  ["شرح صحیح", "شرح صحيح", "شرح سنن", "شرح ریاض", "شرح رياض", "شرح الاربعین", "شرح الأربعين", "شرح مشکوة", "شرح مشکوۃ", "شرح مشکاۃ",
                                    "شرح جامع ترمذی", "شرح ترمذی", "شرح الترمذی", "شرح نسائی", "شرح ابو داود", "شرح ابی داود", "شرح مسلم", "شرح بخاری", "شرح البخاری",
                                    "شرح مسند", "شرح موطا", "شرح شمائل", "شرح النووی", "انوار المصابیح", "مرآۃ المناجیح", "مرآة المناجيح", "مراۃ المناجیح",
                                    "mirat ul manajih", "فتح الباری", "فتح الباري", "عمدة القاري", "عمدۃ القاری", "مرقاة", "مرقاۃ", "اشعۃ اللمعات", "نزہۃ القاری",
                                    "نزہتہ القاری", "نعمۃ الباری", "تحفۃ الاحوذی", "خیر الصالحین", "sharah bukhari", "sharh bukhari", "sharah sahih", "sharh sahih",
                                    "sharah sunan", "sharh sunan", "sharah jame", "sharah jami tirmizi", "sharah jami tirmidhi", "sharh jami tirmidhi", "sharah tirmizi",
                                    "sharah mishkat", "sharh mishkat", "sharah riyaz", "sharah riaz", "sharh riyad", "sharah muslim", "sharah abu dawood",
                                    "sharah nasai", "sharah ibn", "sharah shamail", "sharah musnad", "mirqat ul mafatih", "mirqat al mafatih",
                                    "tafheem ul bukhari", "tafheem bukhari", "nuzhat ul qari", "nuzha tul qari", "nemat ul bari", "anwar ul masabih", "khair us saliheen"]),
    ("tafsir",     "تفسیر",        ["تفسیر", "تفسير", "tafsir", "tafseer", "tafheem", "تفہیم القرآن", "خزائن العرفان", "نور العرفان", "ضیاء القرآن", "معارف القرآن", "صراط الجنان",
                                    "maariful quran", "zia ul quran", "sirat ul jinan", "روح البیان", "ruh ul bayan", "تبیان القرآن", "tibyan ul quran", "तफसीर", "तफ़सीर"]),
    ("usul_hadith","اصولِ حدیث",   ["مصطلح", "اصول حدیث", "اصول الحدیث", "علوم الحديث", "اسماء الرجال", "جرح", "rijal", "usool e hadees", "usul al-hadith", "نخبۃ الفکر", "نزہۃ النظر"]),
    ("hadith",     "حدیث",         ["حدیث", "حديث", "احادیث", "أحاديث", "صحیح", "صحيح", "سنن", "مسند", "مشکوة", "مشکوۃ", "مشكاة", "موطا", "ریاض الصالحین", "رياض الصالحين",
                                    "اربعین", "حصن الحصين", "حصن الحصین", "معانی الآثار", "معانی الاثار", "طحاوی شریف", "بلوغ المرام", "مجمع الزوائد", "hadith", "hadees",
                                    "ahadees", "ahadith", "sunan", "musnad", "mishkat", "riyad", "riyaz us", "riaz us", "riyadh us", "hisn al hasin", "hisn ul hasin",
                                    "hisnul hasin", "bukhari", "sahih muslim", "muwatta", "arbaeen", "forty hadith", "bulugh ul maram", "tahawi sharif", "maani al athar", "हदीस", "अहादीस", "बुखारी", "सहीह"]),
    ("usul_fiqh",  "اصولِ فقہ",    ["اصول فقہ", "اصول الفقه", "أصول الفقه", "usul al-fiqh", "usool e fiqh", "نور الانوار", "اصول الشاشی", "اصول شاشی", "usool e shashi",
                                    "usul ash shashi", "حسامی", "توضیح و تلویح", "التوضیح والتلویح"]),
    ("tasawwuf",   "تصوف",         ["تصوف", "تصوّف", "سلوک", "سلوك", "اولیاء", "أولياء", "ملفوظات", "مکتوبات", "مكتوبات", "کشف المحجوب", "كشف المحجوب", "احیاء علوم", "إحياء علوم",
                                    "مثنوی", "مثنوي", "مکاشفۃ القلوب", "کیمیائے سعادت", "کیمیاے سعادت", "کیمیائے سعادت", "فتوح الغیب", "غنیۃ الطالبین", "عوارف المعارف",
                                    "فوائد الفؤاد", "تنبیہ الغافلین", "اصلاح نفس", "تزکیہ", "اخلاق", "رقائق", "sufi", "tasawwuf", "kashf al mahjoob", "kashf ul mahjoob",
                                    "kashful mahjoob", "ihya", "masnavi", "mathnawi", "maktubat", "malfuzat", "malfoozat", "auliya", "awliya", "mukashafa", "kimiya", "keemiya", "kimiya e saadat", "mukashifat", "mukashfa",
                                    "futooh ul ghaib", "futooh al ghaib", "futuh al ghaib", "ghunyat", "tanbeeh ul ghafileen", "tazkiya", "akhlaq", "islah", "तसव्वुफ", "तसव्वुफ़", "औलिया", "सूफी", "सूफ़ी", "अखलाक", "अख़लाक़"]),
    ("fiqh",       "فقہ",          ["فقہ", "فقه", "مسائل", "احکام", "أحكام", "نماز", "صلاة", "زکوة", "زکوۃ", "زكاة", "طلاق", "نکاح", "نكاح", "میراث", "فرائض", "بہار شریعت",
                                    "بہشتی زیور", "جنتی زیور", "الہدایہ", "هداية", "ہدایہ", "قدوری", "قدوري", "کنز الدقائق", "رد المحتار", "نور الایضاح", "رسم المفتی",
                                    "رمضان", "روزہ", "روزے", "عمرہ", "=حج", "قربانی", "غسل", "کفن", "تکفین", "جنازہ", "=میت", "ghusl", "kafan", "janaza", "hidaya", "hedaya", "quduri", "fiqh", "namaz", "salah", "zakat", "talaq", "nikah",
                                    "masail", "bahar e shariat", "bahare shariat", "bahishti zewar", "behishti zewar", "jannati zewar", "hanafi", "noor ul aizah",
                                    "noor ul idah", "rasm ul mufti", "rasmil mufti", "ramazan", "ramadan", "roza", "hajj", "umrah", "qurbani", "फिकह", "फिक्ह", "फ़िक़्ह", "नमाज", "मसाइल", "अहकाम", "जकात", "ज़कात", "रोजा", "रोज़ा", "रमजान", "रमज़ान", "निकाह", "तलाक", "उमरा", "कुरबानी", "कुर्बानी", "गुस्ल", "जनाजा", "जनाज़ा", "इस्लामी अहकाम"]),
    ("aqaid",      "عقائد",        ["عقائد", "عقیدہ", "عقيدة", "العقائد", "توحید", "توحيد", "الإيمان", "تقویۃ الایمان", "علم الكلام", "بدعت", "شرک", "جاء الحق", "ختم نبوت",
                                    "ختم نبوۃ", "دجال", "قیامت", "aqeedah", "aqida", "aqaid", "aqeeda", "creed", "tauheed", "tawheed", "shirk", "bidat", "jaa al haq",
                                    "taqwiyat", "khatm e nabuwat", "khatme nabuwat", "dajjal", "qayamat", "qiyamat", "अकाइद", "अकीदा", "अक़ीदा", "तौहीद", "शिर्क", "बिदअत", "दज्जाल", "कियामत", "क़ियामत"]),
    ("azkar",      "دعا و اذکار",  ["دعا", "دعائیں", "ادعیہ", "اذکار", "الاذکار", "الأذكار", "وظائف", "وظیفہ", "اوراد", "درود", "دلائل الخیرات", "مناجات", "حزب البحر",
                                    "dua", "duain", "duas", "duaen", "azkar", "adhkar", "azkaar", "wazaif", "wazifa", "darood", "durood", "dalail ul khairat", "munajat", "दुआ", "दुआएं", "दुआएँ", "वजाइफ", "वज़ाइफ़", "वजीफा", "दुरूद", "अज़कार", "अजकार"]),
    ("naat",       "نعت و شاعری",  ["نعت", "نعتیہ", "نعتیں", "منقبت", "قصیدہ", "قصیدة", "قصائد", "بردہ", "بردة", "حدائق بخشش", "حدائق بخشش", "کلام رضا", "دیوان", "ديوان",
                                    "کلیات", "كليات", "=شعر", "=اشعار", "شاعری", "=غزل", "=غزلیات", "=نظم", "=نظمیں", "مرثیہ", "مراثی", "نوحے", "نوحہ", "naat", "naats", "nat sharif",
                                    "manqabat", "qasida", "qaseeda", "qaseedah", "qasidah", "burda", "burdah", "hadaiq", "kalam e raza", "diwan", "divan", "kulliyat",
                                    "poetry", "poems", "shayari", "shairi", "=ghazal", "=ghazals", "=ghazliyat", "marsiya", "noha", "=नात", "नातिया", "मनकबत", "कसीदा", "क़सीदा"]),
    ("seerah",     "سیرت",         ["سیرت", "سيرة", "السيرة", "میلاد", "مولد", "شمائل", "مدارج النبوۃ", "مدارج النبوت", "الرحیق المختوم", "الرحيق المختوم", "الشفا", "seerat",
                                    "seerah", "sirah", "milad", "mawlid", "shamail", "raheeq", "madarij", "madaraj", "मीलाद"]),
    ("quran",      "علوم القرآن",  ["علوم القرآن", "قرآن", "قران", "القرآن", "تجوید", "تجويد", "قراءات", "پارہ", "الفوز الکبیر", "quran", "koran", "tajweed", "tajwid",
                                    "para ", "fauz ul kabeer", "fouz ul kabeer", "alfouz ul kabeer", "कुरआन", "क़ुरआन", "कुरान", "क़ुरान", "तजवीद", "=पारा"]),
    ("tarajim",    "تراجم و سوانح", ["تذکرہ", "تذكرة", "طبقات", "تراجم", "سوانح", "حالات زندگی", "اخبار الاخیار", "صحابہ", "صحابة", "خلفائے", "خلفاء",
                                    "biography", "tazkira", "tazkirah", "sawaneh", "sawanih", "tabaqat", "tabqat", "akhbar ul akhyar", "sahaba", "khulafa", "तज़किरा", "तजकिरा", "सवानेह", "जीवनी", "सहाबा", "सहाबी"]),
    ("tareekh",    "تاریخ",        ["تاریخ", "تاريخ", "یزید", "کربلا", "شہادت نامہ", "history", "tareekh", "tarikh", "yazeed", "yazid", "karbala", "इतिहास", "तारीख", "करबला", "कर्बला"]),
    ("lugha",      "لغت و ادب",    ["=لغت", "=لغة", "=اللغة", "لغات", "lughat", "قاموس", "معجم", "ادب", "أدب", "گلستان", "گلستاں", "بوستان", "بوستاں", "کریما", "فارسی", "انشاء", "الانشاء", "تسہیل المصادر", "tasheel ul masadir", "tasheelul masaadir",
                                    "منثورات", "مقامات حریری", "مقامات حریریہ", "maqamat e hariri", "maqamat al hariri", "القراءۃ الراشدۃ", "القراءہ الراشدہ", "العربیۃ", "العربیہ", "العربيہ", "dictionary", "gulistan", "bostan",
                                    "boostan", "karima", "kareema", "farsi", "persian", "insha", "adab"]),
    ("nahw",       "نحو و صرف",    ["نحو", "صرف", "الصرف", "بلاغت", "بلاغة", "البلاغہ", "کافیہ", "شرح جامی", "مختصر المعانی", "مختصر معانی", "تلخیص المفتاح", "علم الصیغہ",
                                    "فصول اکبری", "پنج گنج", "grammar", "nahw", "nahv", "nahav", "sarf", "kafia", "kafiya", "sharah jami", "mulla jami",
                                    "mukhtasar ul maani", "mukhtasar al maani", "talkhees ul miftah", "ilm us seegha"]),
    ("mantiq",     "منطق و فلسفہ", ["منطق", "فلسفہ", "فلسفة", "مرقات", "شرح تہذیب", "شرح تہزیب", "تہذیب المنطق", "قطبی", "ایساغوجی", "سلم العلوم", "مناظرہ", "rashidiya",
                                    "logic", "philosophy", "mantiq", "mirqat", "munazra", "munazara"]),
]
# checked before FANN_RULES: names that contain another fann's keyword ("ہدایۃ النحو" is grammar, not "ہدایہ" fiqh)
FANN_OVERRIDES = [
    ("nahw", ["ہدایۃ النحو", "ہدایہ النحو", "hidaya tul nahw", "hidaya tul nahv", "hidayat un nahw", "hadiaya tul nahve", "hidaya tun nahw"]),
    ("mantiq", ["شرح علی المرقات", "مناظرہ رشیدیہ"]),
    ("quran", ["کنز الایمان", "kanz ul iman", "kanzul iman"]),
]
FANN_LABELS = {k: label for k, label, _ in FANN_RULES}
FANN_LABELS["other"] = "دیگر"

_DIAC = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ‌‍‎‏]")
_VOL = re.compile(r"(جلدیں|جلد|ج|الجزء|جزء|حصہ|حصه|المجلد|مجلد|jild|jilid|juz|vol\.?|volume|part|v\.)[\s._#:-]*[\d٠-٩۰-۹]+", re.I)


def volume_of(*texts) -> int | None:
    """Volume number named in a title or identifier ("جلد 3", "jild-03", "Vol. 2"), else None."""
    for t in texts:
        m = _VOL.search(re.sub(r"[_-]", " ", str(t or "")))
        if m:
            d = re.search(r"[\d٠-٩۰-۹]+$", m.group(0)).group(0)
            return int(d.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")))
    return None


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    s = _DIAC.sub("", s)
    s = (s.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک").replace("ة", "ہ")
          .replace("ه", "ہ").replace("ھ", "ہ").replace("ۀ", "ہ").replace("ۃ", "ہ").replace("أ", "ا")
          .replace("إ", "ا").replace("آ", "ا").replace("ٱ", "ا").replace("ؤ", "و"))
    s = s.replace("\u093c", "")  # Devanagari nukta: "नमाज़" and "नमाज" are the same word
    # Devanagari vowel signs are not \w, so keep that block whole (otherwise Hindi words fall apart)
    s = re.sub(r"[^\w\s\u0900-\u0963\u0966-\u097f]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def work_key(title: str, author: str = "") -> str:
    """Key that groups volumes / editions of the same book together."""
    t = _VOL.sub(" ", str(title or ""))
    t = re.sub(r"[\d٠-٩۰-۹]+", " ", t)
    t = norm(t)
    words = t.split()
    arabic = [w for w in words if re.search(r"[؀-ۿ]", w)]
    if arabic:  # mixed titles like "Tafsir e Naeemi تفسیر نعیمی": the Urdu/Arabic part is the stable name
        words = arabic
    t = " ".join(words[:5])  # first words of the title are the stable part
    return t


_AR_RUN = re.compile(r"[؀-ۿ][؀-ۿݐ-ݿ\s\d٠-٩۰-۹\-\(\)،:/]*")
_JUNK_AR = re.compile(r"(مکمل|مكمل|کامل|كامل)\s*[\d٠-٩۰-۹]*\s*(جلدیں|جلدیں|جلد|مجلدات|اجزاء|حصے)?|\(\s*\)|پی ڈی ایف")
_JUNK_EN = re.compile(r"\b(pdf|complete|full|urdu|arabic|book|books|free download|download|ebook|scan(ned)?)\b|\[[^\]]*\]|\.(pdf|docx?)$", re.I)


_ROMAN_PHRASES = {
    "riaz us saliheen": "ریاض الصالحین", "riyaz us saliheen": "ریاض الصالحین",
    "riyad us saliheen": "ریاض الصالحین", "riyadh us saliheen": "ریاض الصالحین",
    "gulistan by shaykh saadi": "گلستان شیخ سعدی", "gulistan by sheikh saadi": "گلستان شیخ سعدی",
    "kashf al mahjoob": "کشف المحجوب", "kashf ul mahjoob": "کشف المحجوب",
    "hisn ul hasin": "حصن حصین", "hisn al hasin": "حصن حصین", "hisnul hasin": "حصن حصین",
    "sahih bukhari": "صحیح بخاری", "saheeh bukhari": "صحیح بخاری",
    "bahar e shariat": "بہار شریعت", "bahare shariat": "بہار شریعت",
    "fatawa rizvia": "فتاویٰ رضویہ", "fatawa razvia": "فتاویٰ رضویہ",
    "mishkat al masabih": "مشکوٰۃ المصابیح", "mishkat ul masabih": "مشکوٰۃ المصابیح",
    "mirat ul manajih": "مرآۃ المناجیح", "tafseer e naeemi": "تفسیر نعیمی",
}
_ROMAN_WORDS = {
    "quran": "قرآن", "koran": "قرآن", "majeed": "مجید", "sahih": "صحیح", "saheeh": "صحیح",
    "bukhari": "بخاری", "gulistan": "گلستان", "shaykh": "شیخ", "sheikh": "شیخ", "saadi": "سعدی",
    "bahar": "بہار", "shariat": "شریعت", "fatawa": "فتاویٰ", "rizvia": "رضویہ", "razvia": "رضویہ",
    "hisn": "حصن", "hasin": "حصین", "mishkat": "مشکوٰۃ", "masabih": "المصابیح", "kashf": "کشف",
    "mahjoob": "المحجوب", "muhammad": "محمد", "urdu": "اردو", "arabic": "عربی", "farsi": "فارسی",
    "translation": "ترجمہ", "tarjamah": "ترجمہ", "tarjama": "ترجمہ", "tarjuma": "ترجمہ",
    "sharah": "شرح", "sharh": "شرح", "jild": "جلد", "volume": "جلد", "vol": "جلد", "volumes": "جلدیں",
    "complete": "مکمل", "pakistani": "پاکستانی", "print": "پرنٹ", "lines": "لائنز", "with": "کے ساتھ",
    "by": "بائے", "the": "دی", "of": "آف", "and": "اینڈ", "us": "اس", "ul": "ال", "al": "ال",
    "e": "اِ", "ibn": "ابن", "imam": "امام", "kitab": "کتاب", "books": "کتب", "book": "کتاب",
}
_ROMAN_DIGRAPHS = (
    ("kh", "خ"), ("gh", "غ"), ("sh", "ش"), ("ch", "چ"), ("zh", "ژ"),
    ("bh", "بھ"), ("dh", "دھ"), ("ph", "پھ"), ("th", "تھ"), ("aa", "آ"),
    ("ee", "ی"), ("ii", "ی"), ("oo", "و"), ("ou", "و"), ("ai", "اے"), ("au", "او"),
)
_ROMAN_LETTERS = {
    "a": "ا", "b": "ب", "c": "ک", "d": "د", "e": "ی", "f": "ف", "g": "گ", "h": "ہ",
    "i": "ی", "j": "ج", "k": "ک", "l": "ل", "m": "م", "n": "ن", "o": "و", "p": "پ",
    "q": "ق", "r": "ر", "s": "س", "t": "ت", "u": "و", "v": "و", "w": "و", "x": "کس",
    "y": "ی", "z": "ز",
}


def transliterate_roman_urdu(text: str) -> str:
    """Approximate Roman Urdu/Islamic names in Urdu script using only stdlib data."""
    n = norm(text)
    if not n or re.search(r"[؀-ۿ]", n):
        return str(text or "")
    for phrase in sorted(_ROMAN_PHRASES, key=len, reverse=True):
        n = re.sub(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", _ROMAN_PHRASES[phrase], n)
    result = []
    for token in n.split():
        if re.fullmatch(r"[a-z]+", token):
            if token in _ROMAN_WORDS:
                result.append(_ROMAN_WORDS[token])
                continue
            out, i = [], 0
            while i < len(token):
                for roman, urdu in _ROMAN_DIGRAPHS:
                    if token.startswith(roman, i):
                        out.append(urdu)
                        i += len(roman)
                        break
                else:
                    out.append(_ROMAN_LETTERS.get(token[i], token[i]))
                    i += 1
            result.append("".join(out))
        else:
            result.append(token)
    return " ".join(result)


def clean_title(title: str) -> str:
    """A readable display name: the Urdu/Arabic name when the uploader gave one, without
    transliterations, file words and 'complete N volumes' tails."""
    t = str(title or "").replace("_", " ").strip()
    runs = [r.strip(" -():،/") for r in _AR_RUN.findall(t)]
    runs = [r for r in runs if len(re.sub(r"[\s\d٠-٩۰-۹]", "", r)) >= 3]
    if runs:
        name = " ".join(runs)
        name = _JUNK_AR.sub(" ", name)
    else:
        name = _JUNK_EN.sub(" ", t)
        name = re.sub(r"\s*[-–|]+\s*$", "", name)
    name = re.sub(r"\s{2,}", " ", name).strip(" -–|,،:")
    return name or t


GENERIC_KEYS = {norm(x) for x in [
    "collection", "collections", "quran", "quran majeed", "quran e majeed", "holy quran", "the holy quran", "al quran",
    "القرآن", "قرآن", "قران", "قرآن مجید", "قران مجید", "القرآن الکریم", "القران الکریم", "مجموع", "مجموعہ", "مجموعة",
    "کتاب", "كتاب", "کتب", "book", "books", "رسائل", "رسالہ", "رسالة", "majmua", "majmoa", "pdf", "urdu", "arabic", "ebook"]}


def is_generic(key: str) -> bool:
    """Titles too general to group different uploads together (e.g. 'Collection', 'القرآن')."""
    k = norm(key)
    return not k or k in GENERIC_KEYS or len(k) < 5


def detect_fann(text: str, subjects: str = "") -> str:
    """Title first (it names the book); archive.org subjects only when the title says nothing."""
    for part in (text, subjects):
        key = _detect(part)
        if key != "other":
            return key
    return "other"


def _hit(n: str, w: str) -> bool:
    whole = w.startswith("=")  # "=شعر": whole word only, so "اشعری" does not count
    nw = norm(w.lstrip("="))
    if not nw:
        return False
    # short Latin keywords must match whole words (e.g. "sarf", "adab")
    if whole or (nw.isascii() and len(nw) <= 5):
        return f" {nw} " in n
    return nw in n


# "سیرت" alone is the Seerah of the Prophet ﷺ only when the title says so; "سیرت امام اعظم" is a biography
_SEERAH_OWN = ["میلاد", "مولد", "شمائل", "مدارج النبوۃ", "مدارج النبوت", "الرحیق المختوم", "الشفا", "سیرت حلبیہ", "ابن ہشام",
               "milad", "mawlid", "shamail", "raheeq", "madarij", "madaraj", "ibn hisham"]
_PROPHET = ["نبی", "النبی", "نبوی", "النبوی", "نبویہ", "النبویہ", "رسول", "الرسول", "مصطفی", "المصطفی", "محمد", "حضور", "سرور کونین",
            "سید المرسلین", "خاتم النبیین", "رحمۃ للعالمین", "رحمت عالم", "سرکار", "آقا", "پیغمبر", "nabi", "nabawi", "nabvi",
            "rasool", "rasul", "prophet", "mustafa", "muhammad", "huzoor", "sarkar", "rehmat", "rahmat"]


def _detect(text: str) -> str:
    n = " " + norm(text) + " "
    for key, words in FANN_OVERRIDES:
        if any(_hit(n, w) for w in words):
            return key
    for key, _label, words in FANN_RULES:
        if any(_hit(n, w) for w in words):
            if key == "seerah" and not any(_hit(n, w) for w in _SEERAH_OWN + ["=" + p for p in _PROPHET]):
                return "tarajim"
            return key
    return "other"


def century_of(death_year_hijri):
    try:
        y = int(death_year_hijri)
    except (TypeError, ValueError):
        return None
    return (y - 1) // 100 + 1 if y > 0 else None

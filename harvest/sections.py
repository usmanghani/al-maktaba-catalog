"""Special sections shown beside the fanns: Darsiyat, manuscripts (مخطوطات) and books about books (تعارفِ کتب).

Darsiyat (درسیات): madrasa syllabus books (Dars-e-Nizami texts, their commentaries and notes).

A book is darsi when its source marks it so (a Dars-e-Nizami collection on archive.org listed with
darsiyat=1 in data/archive-items.csv, Kitabosunnat's "nisabi kutub" tag) or when its title names
Dars-e-Nizami or one of the syllabus texts below. Within the section books are grouped by fann."""
from classify import norm

MARKERS = ["درس نظامی", "درس نظامي", "درسیات", "درسی کتب", "نصابی کتب", "dars e nizami", "dars i nizami",
           "darse nizami", "darsenizami", "darsiyat", "darsiat", "الدرس النظامی"]

# syllabus texts (matn names); their shuruh and notes carry the same name and match too
TEXTS = [
    # sarf, nahw
    "میزان الصرف", "منشعب", "پنج گنج", "علم الصیغہ", "فصول اکبری", "مراح الارواح", "صرف میر", "نحو میر",
    "ہدایۃ النحو", "ہدایہ النحو", "کافیہ", "شرح جامی", "شرح مائۃ عامل", "مائۃ عامل", "شرح ماۃ عامل",
    "تسہیل المصادر", "ارشاد الصرف", "اجراء الصرف", "تمرین الصرف", "تمرین النحو", "زبدۃ النحو",
    "mizan us sarf", "meezan us sarf", "panj ganj", "ilm us seegha", "ilm us sigha", "fusool e akbari",
    "nahw meer", "nahw mir", "nahve meer", "sarf meer", "hidayat un nahw", "hidaya tun nahw", "kafiya", "kafia",
    "sharh jami", "sharah jami",
    # balagha, adab
    "تلخیص المفتاح", "مختصر المعانی", "دروس البلاغہ", "مقامات حریری", "مقامات الحریری", "نفحۃ العرب",
    "دیوان متنبی", "دیوان المتنبی", "دیوان حماسہ", "الحماسہ", "سبع معلقات", "السبع المعلقات", "المعلقات السبع",
    "القراءۃ الراشدۃ", "معلم الانشاء", "نصاب الادب", "talkhees ul miftah", "mukhtasar ul maani",
    "duroos ul balagha", "maqamat e hariri", "nafhat ul arab", "diwan e mutanabbi", "saba muallaqat",
    # mantiq, falsafa
    "ایساغوجی", "مرقات", "تہذیب المنطق", "شرح تہذیب", "قطبی", "سلم العلوم", "ملا حسن", "حمد اللہ", "میر زاہد",
    "تعلیم المنطق", "تیسیر المنطق", "میبذی", "ہدیہ سعیدیہ", "isaghoji", "mirqat", "sharh tahzeeb", "qutbi",
    "sullam ul uloom", "taleem ul mantiq", "taiseer ul mantiq",
    # usul al-fiqh, fiqh
    "اصول الشاشی", "اصول شاشی", "نور الانوار", "حسامی", "التوضیح والتلویح", "توضیح و تلویح", "مسلم الثبوت",
    "قدوری", "کنز الدقائق", "شرح وقایہ", "شرح الوقایہ", "الہدایہ", "ہدایہ اولین", "ہدایہ اخیرین", "نور الایضاح",
    "سراجی", "السراجی", "usool ush shashi", "usul ash shashi", "noor ul anwar", "husami", "quduri", "qudoori",
    "kanz ud daqaiq", "sharh wiqaya", "sharah wiqaya", "noor ul aizah", "noor ul idah", "sirajee", "siraji",
    # aqaid, tafsir, hadith
    "عقیدہ طحاویہ", "العقیدۃ الطحاویۃ", "شرح عقائد", "شرح العقائد", "جلالین", "الجلالین", "بیضاوی", "تفسیر مدارک",
    "الفوز الکبیر", "نخبۃ الفکر", "شرح نخبہ", "نزہۃ النظر", "مشکوۃ المصابیح", "مشکاۃ المصابیح", "مشکوۃ شریف",
    "مقدمہ شیخ عبد الحق", "aqeedah tahawiyyah", "sharh aqaid", "sharah aqaid", "jalalain", "jalalayn", "baizawi",
    "baidawi", "al fauz ul kabeer", "nukhbat ul fikr", "nukhba tul fikr", "mishkat ul masabih", "mishkat sharif",
]
_MARKERS = [" " + norm(m) + " " for m in MARKERS]
_TEXTS = [" " + norm(t) + " " for t in TEXTS if len(norm(t)) >= 4]


def is_darsi(*texts):
    t = " " + norm(" ".join(str(x or "") for x in texts)) + " "
    return any(m in t for m in _MARKERS) or any(x in t for x in _TEXTS)


# manuscripts: hand-written copies (a title or the archive.org subject says so)
_MANUSCRIPT = [" " + norm(w) + " " for w in (
    "مخطوط", "مخطوطہ", "مخطوطة", "مخطوطات", "قلمی نسخہ", "نسخہ قلمی", "قلمی نسخے", "نسخۃ خطیۃ", "نسخہ خطیہ", "خطی نسخہ",
    "makhtoot", "makhtota", "makhtuta", "makhtutat", "makhtootah", "manuscript", "manuscripts", "qalmi nuskha")]
# books about books (تعارفِ کتب): bibliographies, catalogues and works that introduce other books
_TAARUF = [" " + norm(w) + " " for w in (
    "کشف الظنون", "ایضاح المکنون", "ہدیۃ العارفین", "ابجد العلوم", "مفتاح السعادۃ ومصباح السیادۃ",
    "مفتاح السعادۃ و مصباح السیادۃ", "معجم المطبوعات", "تاریخ الادب العربی لبروکلمان", "تاریخ الادب العربی بروکلمان",
    "تاریخ التراث العربی", "فہرس الفہارس", "فہرس الفہارس والاثبات", "الفہرست لابن الندیم", "الفہرست ابن الندیم",
    "فہرست ابن الندیم", "اسماء الکتب", "الرسالۃ المستطرفۃ", "معجم ما الف", "المجمل المعدد", "معجم المصنفات",
    "فہرست تصانیف", "فہرست کتب", "فہرس الکتب", "فہرست مخطوطات", "فہرس المخطوطات", "فہرست کتب خانہ",
    "کتابیات", "ببلیوگرافی", "تعارف کتب", "تعارف الکتب", "التعریف بالکتب", "کتب کا تعارف", "کتابوں کا تعارف",
    "تعارف درس نظامی", "درس نظامی کا تعارف", "درسی کتب کا تعارف", "تصانیف کا تعارف", "تالیفات کا تعارف",
    "kashf uz zunoon", "kashf al zunun", "kashf az zunun", "abjad ul uloom", "hadiyyat ul arifeen", "fihrist ibn nadim",
    "ibn al nadim", "kitabiyat", "bibliography", "taaruf e kutub", "taruf e kutub", "kutub ka taaruf",
    "kitabon ka taaruf", "brockelmann")]
_TAARUF_EXACT = {norm(w) for w in ("الفہرست", "الفهرست", "al fihrist", "fihrist")}
_TAARUF_WORD = norm("تعارف")
_NOT_TAARUF = [" " + norm(w) + " " for w in ("المراق", "الجنون", "kashaf ul zanoon anil miraq")]
_LIBRARY = [" " + norm(w) + " " for w in ("کتب خانے", "کتب خانہ", "کتب خانوں")]
_BOOK_WORDS = [" " + norm(w) + " " for w in ("کتب", "کتاب", "کتابوں", "تصانیف", "تالیفات", "مصنفات", "درس نظامی", "الکتب")]


def is_manuscript(*texts):
    t = " " + norm(" ".join(str(x or "") for x in texts)) + " "
    return any(m in t for m in _MANUSCRIPT)


def is_taaruf(*titles):
    """A bibliography, catalogue or other book whose subject is other books."""
    for x in titles:
        if not x:
            continue
        n = norm(str(x))
        t = " " + n + " "
        if any(m in t for m in _NOT_TAARUF):
            continue
        if n in _TAARUF_EXACT or any(m in t for m in _TAARUF):
            return True
        for lib in _LIBRARY:
            t = t.replace(lib, " ")
        if _TAARUF_WORD in n and any(w in t for w in _BOOK_WORDS):
            return True
    return False

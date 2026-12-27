"""Regression tests for title classification, generic grouping and author matching."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harvest"))

from classify import detect_fann, is_generic, transliterate_roman_urdu, work_key  # noqa: E402
from sections import is_manuscript, is_taaruf  # noqa: E402
from harvest import attribute, is_uploader, load_authors, load_uploaders, match_author  # noqa: E402


class ClassificationTests(unittest.TestCase):
    def test_regression_titles(self):
        cases = {
            "Riaz Us Saliheen": "hadith",
            "Kashf al-Mahjoob": "tasawwuf",
            "Gulistan by Shaykh Saadi": "lugha",
            "مرآۃ المناجیح شرح مشکوٰۃ المصابیح": "sharh_hadith",
            "Hisn ul Hasin": "hadith",
            "Tafheem-ul-Bukhari Urdu Sharah Sahih al-Bukhari": "sharh_hadith",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(detect_fann(title), expected)

    def test_archive_subject_is_used_when_title_is_uninformative(self):
        self.assertEqual(detect_fann("Untitled scan", "hadith collection"), "hadith")

    def test_generic_titles_are_not_grouped_but_volumes_are(self):
        for title in ("Collection", "Quran", "Holy Quran", "القرآن", "قرآن", "مجموع"):
            with self.subTest(title=title):
                self.assertTrue(is_generic(work_key(title)))
        self.assertEqual(work_key("Bahar e Shariat Jild 1"), work_key("Bahar e Shariat Jild 2"))

    def test_romanized_titles_are_rendered_in_urdu_script(self):
        self.assertEqual(transliterate_roman_urdu("Riaz Us Saliheen"), "ریاض الصالحین")
        self.assertTrue(transliterate_roman_urdu("Gulistan by Shaykh Saadi").startswith("گلستان شیخ سعدی"))


class AuthorMatchingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.authors = load_authors()

    def test_known_work_in_title_identifies_author(self):
        author = match_author("ISLAMIC-BOOKS-LIBRARY", "Tafsir e Naeemi", self.authors)
        self.assertIsNotNone(author)
        self.assertEqual(author["display"], "مفتی احمد یار خان نعیمی")
        self.assertEqual(author["maslak"], "ahlesunnat")

    def test_commentary_does_not_credit_original_author(self):
        author = match_author("unknown uploader", "شرح ریاض الصالحین", self.authors)
        self.assertIsNone(author)

    def test_jilani_transliteration_matches_known_uploader_alias(self):
        author = match_author("Shaykh Abdul Qadir Jilani", "Ghunyat al-Talibeen", self.authors)
        self.assertIsNotNone(author)
        self.assertEqual(author["display"], "شیخ عبد القادر جیلانی")
        self.assertEqual(author["maslak"], "ahlesunnat")

    def test_ibn_khaldun_variant_matches(self):
        author = match_author("ALLAMAH IBN E KHALDUN (RA)", "Tareekh Ibn e Khaldoon", self.authors)
        self.assertIsNotNone(author)
        self.assertEqual(author["display"], "ابن خلدون")
        self.assertEqual(author["death"], "808")
        self.assertEqual(author["maslak"], "ahlesunnat")


class FannTests(unittest.TestCase):
    def test_naat_and_poetry(self):
        for title in ("حدائقِ بخشش", "شرح حدائق بخشش", "قصیدہ بردہ شریف اردو ترجمہ", "کلیات نصیر گیلانی"):
            with self.subTest(title=title):
                self.assertEqual(detect_fann(title), "naat")
        # "شعر" only as a whole word: Imam Ash'ari is not poetry
        self.assertNotEqual(detect_fann("الابانہ عن اصول الدیانہ للاشعری"), "naat")
        # "Ghazali" is not "ghazal"
        self.assertEqual(detect_fann("Mukashifat ul quloob By Imam Ghazali urdu Translation"), "tasawwuf")
        self.assertEqual(detect_fann("Keemiya e Saadat By Imam Ghazli urdu Translation"), "tasawwuf")

    def test_former_other_titles(self):
        cases = {
            "مکاشفۃ القلوب": "tasawwuf", "شرح نور الایضاح": "fiqh", "شرح اصول شاشی": "usul_fiqh",
            "اشرف الانشاء": "lugha", "شرح میزان الصرف": "nahw", "صبح و شام کے مسنون اذکار": "azkar",
            "Tabaqat Ibn Saad": "tarajim", "شرح معانی الآثار": "hadith", "مختار النحو شرح ہدایۃ النحو": "nahw",
            "Sharah Jami Tirmizi Shareef": "sharh_hadith", "حجۃ اللہ البالغہ": "other", "کنز الایمان": "quran",
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                self.assertEqual(detect_fann(title), expected)


class AttributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.authors = load_authors()
        cls.uploaders = load_uploaders()

    def attr(self, creator, title):
        return attribute(creator, title, detect_fann(title), self.authors, self.uploaders)

    def test_commentary_does_not_take_original_authors_maslak(self):
        for creator, title in (("امام ابن ماجہ", "شرح سنن ابن ماجہ"), ("", "اشرف الہدایہ"), ("Imam Bukhari", "Tafheem ul Bukhari")):
            with self.subTest(title=title):
                a, name, maslak = self.attr(creator, title)
                self.assertIsNone(a)
                self.assertEqual(maslak, "")

    def test_commentary_by_its_own_author_is_kept(self):
        self.assertEqual(self.attr("حافظ ابن حجر عسقلانی", "فتح الباری شرح صحیح بخاری")[1], "حافظ ابن حجر عسقلانی")
        self.assertEqual(self.attr("امام نووی", "شرح النووي على مسلم")[1], "امام نووی")
        self.assertEqual(self.attr("", "شرح فقہ اکبر ملا علی قاری")[1], "ملا علی قاری")

    def test_commentator_named_in_creator_field(self):
        creator = "امام احمد رضا خان علیہ الرحمہ, شارح مفتی فیض احمد اویسی علیہ الرحمہ"
        self.assertEqual(self.attr(creator, "Al Haqaiq Fi Al Hadaiq Al Maruf Sharah Hadaiq e Bakhshish")[1], "مفتی فیض احمد اویسی")

    def test_named_translator_decides_maslak_of_hadith_translation(self):
        a, name, maslak = self.attr("", "Sahih Muslim - Urdu Translation by Shaykh Muhammad Abdullah")
        self.assertEqual(name, "امام مسلم بن الحجاج")
        self.assertEqual(maslak, "")
        self.assertEqual(self.attr("امام مسلم بن الحجاج", "صحیح مسلم ـ اردو ترجمہ")[2], "ahlesunnat")

    def test_uploader_is_not_shown_as_author(self):
        self.assertTrue(is_uploader("Md Saif Khan Misbahi", self.uploaders))
        self.assertTrue(is_uploader("https://maktabatzeenatfatima.wordpress.com", self.uploaders))
        self.assertFalse(is_uploader("مفتی احمد یار خان نعیمی", self.uploaders))
        a, name, maslak = self.attr("Md Saif Khan Misbahi", "مشکوۃ المصابیح جلد دوم")
        self.assertEqual(name, "")
        # an uploader never blocks the real author found in the title
        self.assertEqual(self.attr("زوہیب حسن عطاری", "تبیان القرآن")[1], "علامہ غلام رسول سعیدی")


class NewSourceTests(unittest.TestCase):
    def test_darsiyat_titles(self):
        from sections import is_darsi
        for title in ("ہدایۃ النحو مع حاشیہ", "Kafiya Urdu Sharah", "درس نظامی کی کتب", "قدوری مترجم"):
            with self.subTest(title=title):
                self.assertTrue(is_darsi(title))
        for title in ("فتاوی رضویہ", "تفسیر نور الہدیٰ", "محمد اللہ کی سوانح"):
            with self.subTest(title=title):
                self.assertFalse(is_darsi(title))

    def test_kitabosunnat_card_and_pdf(self):
        from sources import kitabosunnat
        card = ('<div class="horizontal-book-box-main"><div class="horizontal-book-lable"><span>1</span> #500</div>'
                '<h3>مصنف : <a href="https://kitabosunnat.com/musannifeen/x">حبیب الرحمن</a></h3><p>مشاہدات:74845</p>'
                '<img src="https://kitabosunnat.com/book_images/a_thumb.jpg" /><div class="book-total-pages">صفحات:39</div>'
                '<h2><a href="https://kitabosunnat.com/kutub-library/akhirat">آخرت(مطالعہ حدیث کورس)</a></h2>'
                '<p>(جمعرات 24 جنوری 2013ء)</p><li><a href="https://kitabosunnat.com/kutub-library/kutub-library/'
                'taleem-w-talum-aur-deeni-madaris/nisabi-kutub" class="gradAll">نصابی کتب </a></li>')
        c = kitabosunnat.parse_list(card)[0]
        self.assertEqual((c["num"], c["title"], c["author"], c["views"], c["year"]),
                         ("500", "آخرت(مطالعہ حدیث کورس)", "حبیب الرحمن", 74845, "2013"))
        self.assertIn("nisabi-kutub", c["tags"][0][0])
        page = '<a href="https://kitabosunnat.com/download-book-pdf?url=https%253A%252F%252Fbooks.kitabosunnat.com%252FBooks_Data%252F472%252FTafseer%2BIbne%2B%2528T%2529.pdf">'
        old_get, kitabosunnat.get = kitabosunnat.get, lambda url: page
        try:
            self.assertEqual(kitabosunnat.pdf_of("x"), "https://books.kitabosunnat.com/Books_Data/472/Tafseer%20Ibne%20%28T%29.pdf")
        finally:
            kitabosunnat.get = old_get



class HanafiMaktabaTests(unittest.TestCase):
    def test_parse_books_pdf_urls_and_fann(self):
        from sources import hanafimaktaba
        catalog = ('window.CAT={"books":['
                   '{"key":"hidaya","kind":"f","nm":"الهداية","au":"المرغيناني (ت 593هـ)","role":"متن","ed":"دار الكتب"},'
                   '{"key":"nawawi","kind":"h","nm":"المنهاج شرح صحيح مسلم","au":"النووي","role":"شرح","ed":""}]};')
        deploy = ('window.PDFS={'
                  '"hidaya":[["1","pdf/hidaya-1.pdf",100,"الهداية - ج 1.pdf"],'
                  '["2","pdf/hidaya-2.pdf",200,"الهداية - ج 2.pdf"]],'
                  '"nawawi":[["1","scans/nawawi-1.pdf",300,"المنهاج شرح صحيح مسلم - ج 1.pdf"]]};')
        books = hanafimaktaba.parse(catalog, deploy)
        self.assertEqual([b["id"] for b in books], ["hanafimaktaba:hidaya", "hanafimaktaba:nawawi"])
        self.assertEqual(books[0]["pdf"], "https://hanafimaktaba.pages.dev/pdf/hidaya-1.pdf")
        self.assertEqual(books[1]["pdf"], "https://hanafimaktaba.pages.dev/scans/nawawi-1.pdf")
        self.assertEqual(books[0]["title"], "الهداية")
        self.assertEqual(books[1]["title"], "المنهاج شرح صحيح مسلم")
        self.assertEqual(books[0]["fann"], "fiqh")
        self.assertEqual(books[1]["fann"], "sharh_hadith")
        self.assertTrue(all(b["lang"] == "ar" for b in books))
        self.assertEqual(books[0]["page"], "https://hanafimaktaba.pages.dev/#/b/hidaya")
        self.assertEqual(books[0]["description"], "دار الكتب")


class IhyaTests(unittest.TestCase):
    def test_parse_manuscripts_metadata(self):
        from sources import ihya
        page = '<script>window.__IHYA_DATA__={"ms":"/data/manuscripts.abc123.json","sch":"/data/scholars.x.json"}</script>'
        self.assertEqual(ihya.find_data_url(page), "https://ihya.in/data/manuscripts.abc123.json")
        rows = [
            {"ms_id": "MS-0001", "title_ar": "حجة الله البالغة", "title_en": "Hujjat Allah al-Balighah",
             "author_ar": "الشاه ولي الله الدهلوي", "subject_en": "Hadith & Prophetic Traditions",
             "language_en": "Arabic", "copy_date_en": "1215 AH / 1800 CE", "cover_img": "assets/ms1.jpg",
             "incipit_ar": "الحمد لله"},
            {"ms_id": "MS-0002", "title_ar": "الفوز الكبير", "title_en": "Al-Fawz al-Kabir",
             "author_en": "Shah Wali Allah", "subject_en": "Principles of Jurisprudence (Usul al-Fiqh)",
             "language_en": "Persian", "year": "1180"},
            {"ms_id": "MS-0003", "title_ar": "کتاب", "author_ar": "عالم",
             "subject_en": "Quranic Exegesis (Tafsir)", "language_en": "Urdu"},
            {"ms_id": "MS-0004", "title_ar": "", "title_en": "English work", "author_en": "Author",
             "subject_en": "Logic & Philosophy", "language_en": "Hindi"},
        ]
        books = ihya.parse(rows)
        self.assertEqual([b["id"] for b in books],
                         ["ihya:MS-0001", "ihya:MS-0002", "ihya:MS-0003", "ihya:MS-0004"])
        self.assertEqual(books[0]["lang"], "ar")
        self.assertEqual(books[1]["lang"], "ar")
        self.assertEqual(books[2]["lang"], "ur")
        self.assertEqual(books[3]["lang"], "hi")
        self.assertEqual(books[0]["fann"], "hadith")
        self.assertEqual(books[1]["fann"], "usul_fiqh")
        self.assertEqual(books[2]["fann"], "tafsir")
        self.assertEqual(books[3]["fann"], "mantiq")
        self.assertEqual(books[0]["page"], "https://ihya.in/manuscripts/MS-0001")
        self.assertEqual(books[0]["cover"], "https://ihya.in/assets/ms1.jpg")
        self.assertEqual(books[0]["year"], "1800")
        self.assertTrue(all(b["pdf"] == "" and b["manuscript"] for b in books))


class MawsuaTests(unittest.TestCase):
    def test_parse_page_and_books(self):
        import json as _json
        from sources import mawsua
        payload = {"categories": [
            {"id": 1, "name": "المذهب الحنفي", "books": [
                {"id": 40929, "title": "مختصر القدوري", "authorName": "القدوري", "discipline": "fiqh",
                 "categoryName": "المذهب الحنفي", "deathYearAH": 428},
                {"id": 2, "title": "كتاب في الأصول", "authorShort": "مؤلف", "discipline": "usul",
                 "categoryName": "أصول فقه الحنفية"}]},
            {"id": 2, "name": "أصول فقه الحنفية", "books": [
                {"id": 2, "title": "كتاب في الأصول", "authorShort": "مؤلف", "discipline": "usul",
                 "categoryName": "أصول فقه الحنفية"}]},
        ]}
        inner = '0:["$","div",null,' + _json.dumps(payload, ensure_ascii=False) + ']'
        html = '<script>self.__next_f.push([1,' + _json.dumps(inner, ensure_ascii=False) + '])</script>'
        raw = mawsua.books_from_page(html)
        self.assertEqual(sorted(b["id"] for b in raw), [2, 40929])
        books = mawsua.parse(raw)
        self.assertEqual(len(books), 2)
        by_id = {b["id"]: b for b in books}
        self.assertEqual(by_id["mawsua:40929"]["page"], "https://www.mawsua.com/book/40929")
        self.assertEqual(by_id["mawsua:40929"]["author"], "القدوري")
        self.assertEqual(by_id["mawsua:40929"]["fann"], "fiqh")
        self.assertEqual(by_id["mawsua:2"]["fann"], "usul_fiqh")
        self.assertEqual(by_id["mawsua:2"]["author"], "مؤلف")
        self.assertTrue(all(b["pdf"] == "" and b["lang"] == "ar" for b in books))


class SectionsTest(unittest.TestCase):
    def test_books_about_books(self):
        for t in ("كشف الظنون عن أسامي الكتب والفنون", "الفهرست", "تعارف درس نظامی", "المجمل المعدد لتالیفات المجدد"):
            self.assertTrue(is_taaruf(t), t)
        # a book's own preface or an introduction to a subject is not a book about books
        for t in ("مقدمہ ابن خلدون", "تعارفِ اسلام", "فہرست مضامین", "مقدمة في أصول التفسير"):
            self.assertFalse(is_taaruf(t), t)

    def test_manuscripts(self):
        self.assertTrue(is_manuscript("قلمی نسخہ فتاوی"))
        self.assertFalse(is_manuscript("قلمی دوات"))

if __name__ == "__main__":
    unittest.main()

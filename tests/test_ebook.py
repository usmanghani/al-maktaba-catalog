import io
import unittest
import zipfile

from maktaba.ebook import build_epub


class EpubTests(unittest.TestCase):
    def test_epub_structure_and_pages(self):
        data = build_epub("کتاب", "مصنف", "ur", [(1, "پہلا صفحہ کا متن۔"), (2, "دوسرا صفحہ کا متن۔")])
        self.assertTrue(data.startswith(b"PK"))
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            self.assertIn("mimetype", names)
            self.assertIn("META-INF/container.xml", names)
            self.assertIn("OEBPS/content.opf", names)
            self.assertIn("OEBPS/page-1.xhtml", names)
            self.assertIn("OEBPS/page-2.xhtml", names)
            self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
            opf = zf.read("OEBPS/content.opf").decode("utf-8")
            self.assertIn("کتاب", opf)
            self.assertIn("ur", opf)
            self.assertIn('dir="rtl"', zf.read("OEBPS/page-1.xhtml").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()

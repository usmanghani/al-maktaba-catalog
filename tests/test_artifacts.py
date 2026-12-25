import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from PIL import Image

from maktaba import artifacts


def _make_image(path: Path, color: str, size=(320, 180), fmt="PNG") -> Path:
    Image.new("RGB", size, color).save(path, format=fmt)
    return path


class ArtifactsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_build_pdf_with_text_and_image(self):
        image = _make_image(self.tmp / "cover.png", "navy")
        out = self.tmp / "nested" / "book.pdf"
        result = artifacts.build_pdf(
            out,
            title="Test Book",
            author="Author",
            lang="ur",
            sections=[
                {"heading": "پہلا باب", "text": "یہ اردو متن ہے۔\n\nدوسری سطر۔"},
                {"heading": "Image", "text": "English text body", "images": [image]},
            ],
        )
        self.assertTrue(out.is_file())
        self.assertEqual(result["path"], str(out))
        self.assertEqual(result["size"], out.stat().st_size)
        self.assertGreater(result["size"], 1000)
        self.assertGreaterEqual(result["pages"], 3)
        with open(out, "rb") as handle:
            self.assertEqual(handle.read(5), b"%PDF-")

    def test_build_pdf_with_jpeg_only(self):
        image = _make_image(self.tmp / "photo.jpg", "red", fmt="JPEG")
        out = self.tmp / "photo.pdf"
        result = artifacts.build_pdf(out, title="Photos", sections=[{"images": [image]}])
        self.assertTrue(out.is_file())
        self.assertEqual(result["pages"], 1)
        with open(out, "rb") as handle:
            self.assertEqual(handle.read(4), b"%PDF")

    def test_build_epub_creates_valid_archive(self):
        out = self.tmp / "nested" / "book.epub"
        result = artifacts.build_epub(
            out,
            title="کتاب",
            author="مصنف",
            lang="ur",
            sections=[
                {"page": 1, "text": "پہلا صفحہ"},
                {"page": 2, "text": "دوسرا صفحہ"},
                {"text": "third page"},
            ],
        )
        self.assertEqual(result["path"], str(out))
        self.assertEqual(result["size"], out.stat().st_size)
        self.assertTrue(zipfile.is_zipfile(out))
        with zipfile.ZipFile(out) as archive:
            names = archive.namelist()
            self.assertIn("mimetype", names)
            self.assertEqual(archive.read("mimetype"), b"application/epub+zip")
            self.assertIn("OEBPS/content.opf", names)
            self.assertIn("OEBPS/page-1.xhtml", names)
            self.assertIn("OEBPS/page-3.xhtml", names)

    def test_build_audio_delegates_and_returns_metadata(self):
        out = self.tmp / "nested" / "speech.mp3"

        def fake_synthesize(text, lang, gender, out_path):
            Path(out_path).write_bytes(b"ID3" + b"\x00" * 64)
            return {"path": out_path, "voice": "ur-PK-AsadNeural", "bytes": 67}

        with mock.patch("maktaba.tts.synthesize", side_effect=fake_synthesize) as synth:
            result = artifacts.build_audio(out, text="سلام", lang="ur", gender="male")
        synth.assert_called_once_with("سلام", "ur", "male", str(out))
        self.assertTrue(out.is_file())
        self.assertEqual(result["path"], str(out))
        self.assertEqual(result["size"], 67)
        self.assertEqual(result["voice"], "ur-PK-AsadNeural")

    def test_build_video_rejects_empty_images(self):
        with self.assertRaises(ValueError):
            artifacts.build_video(self.tmp / "out.mp4", images=[])

    def test_build_video_creates_valid_mp4(self):
        try:
            import imageio_ffmpeg

            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as exc:
            self.skipTest(f"ffmpeg unavailable: {exc}")
        if not (ffmpeg and os.path.isfile(ffmpeg)):
            self.skipTest("ffmpeg binary unavailable")

        first = _make_image(self.tmp / "one.png", "blue")
        second = _make_image(self.tmp / "two.jpg", "green", fmt="JPEG")
        out = self.tmp / "nested" / "slideshow.mp4"
        result = artifacts.build_video(out, images=[first, second], seconds_per_image=0.5)
        self.assertTrue(out.is_file())
        self.assertEqual(result["path"], str(out))
        self.assertEqual(result["size"], out.stat().st_size)
        self.assertGreater(result["size"], 1000)
        self.assertAlmostEqual(result["duration"], 1.0, places=3)
        with open(out, "rb") as handle:
            header = handle.read(16)
        self.assertIn(b"ftyp", header)


if __name__ == "__main__":
    unittest.main()

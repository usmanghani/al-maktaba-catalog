# OCR copyability eval results (`maktaba-ocr-copyability-v1`)

Evaluated: `2026-12-31T00:46:19Z` · threshold CER <= `0.05` · PDFium/Chrome extraction

## Summary

| Metric | Value |
|---|---:|
| Pages evaluated | 7 |
| Copyable searchable PDFs | 7/7 (100%) |
| Original PDFs with good text layer | 0/7 |
| Original PDFs bad/empty/gibberish | 4/7 |
| Mean CER — original PDF | 0.6417 |
| Mean CER — searchable PDF (PDFium) | 0.0018 |
| Mean CER — searchable PDF (MuPDF, if available) | 0.0121 |

## Per-page results

| ID | Category | Lang | Original layer | Orig CER | New CER (PDFium) | New CER (MuPDF) | Copyable | Reversed? |
|---|---|---|---|---:|---:|---:|---|---|
| `ar_hashia_bukhari_p10` | raster_only | ar | bad | 0.9548 | 0.0000 | 0.0012 | yes | no |
| `ur_nahw_meer_p12` | raster_only | ur | bad | 0.9465 | 0.0128 | 0.0304 | yes | no |
| `hi_nehjul_balaghah_p10` | raster_only | hi | bad | 0.9937 | 0.0000 | 0.0000 | yes | no |
| `en_islamic_english_p10` | raster_only | en | empty | 1.0000 | 0.0000 | 0.0000 | yes | no |
| `ar_ahkam_siyam_p5` | text_image | ar | partial | 0.0925 | 0.0000 | 0.0000 | yes | no |
| `ar_63_naik_amaal_p18` | text_image | ar | partial | 0.1661 | 0.0000 | 0.0531 | yes | no |
| `en_tadhkirah_p5` | text_image | en | partial | 0.3381 | 0.0000 | 0.0000 | yes | no |

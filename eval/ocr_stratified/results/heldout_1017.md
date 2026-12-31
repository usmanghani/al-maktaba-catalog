# Held-out OCR validation on `maktaba-ocr-stratified-48-v1`

Model under test: **`deepseek/deepseek-v4.1-flash-1017`** · teacher references: **`claude-opus-5-6`** · max_tokens 16384, `reasoning_effort=none`.

## Overall

| Variant | Pages | Mean CER | Mean WER | Failed pages | Cost/page | Total cost |
|---|---:|---:|---:|---:|---:|---:|
| `baseline` | 48 | 0.3095 | 0.3724 | 2 | $0.00033 | $0.0161 |
| `strips4x2_psys` | 48 | 0.1564 | 0.2294 | 0 | $0.00068 | $0.0325 |

Paired pages: 48 · strips wins/losses on CER: **35/9** · relative mean CER reduction: **49.5%**.

## By language (mean CER)

| Group | Baseline | 4-strip + prompt |
|---|---:|---:|
| lang `ar` | 0.1797 | 0.1428 |
| lang `en` | 0.0149 | 0.0079 |
| lang `hi` | 0.7435 | 0.3714 |
| lang `ur` | 0.3 | 0.1036 |
| era `classical_h7_10` | 0.1552 | 0.1017 |
| era `early_h1_6` | 0.2558 | 0.149 |
| era `later_h11_15` | 0.4328 | 0.2131 |
| era `unclassified` | 0.3602 | 0.1533 |
| role `end_apparatus` | 0.2331 | 0.1395 |
| role `mid_body` | 0.325 | 0.1494 |
| role `prose` | 0.3705 | 0.1803 |

# OCR model comparison on `maktaba-ocr-stratified-48-v1` (48 pages)

Teacher: `claude-opus-5-6` · max_tokens 16384 · DeepSeek `reasoning_effort=none`, Gemini `reasoning_effort=low`.

| Model | Recipe | Pages | Mean CER | Mean WER | Failed | Mean s/page | $/page | ar CER | ur CER | hi CER | en CER |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `deepseek/deepseek-v4.1-flash-1017` | whole | 48 | 0.3349 | 0.3984 | 3 | 4.02 | $0.00031 | 0.1956 | 0.2857 | 0.8444 | 0.014 |
| `deepseek/deepseek-v4.1-flash-1017` | strips4 | 48 | 0.1711 | 0.2435 | 0 | 7.56 | $0.00065 | 0.1423 | 0.101 | 0.4325 | 0.0085 |
| `google/gemini-3.5-flash-lite` | whole | 48 | 0.0884 | 0.1585 | 1 | 2.63 | $0.00175 | 0.0695 | 0.1163 | 0.1522 | 0.0158 |
| `google/gemini-3.5-flash-lite` | strips4 | 48 | 0.0717 | 0.1425 | 0 | 7.41 | $0.00324 | 0.0657 | 0.0727 | 0.1387 | 0.0097 |
| `google/gemini-3.8-flash` | whole | 48 | 0.0378 | 0.0897 | 0 | 5.27 | $0.00313 | 0.0518 | 0.0657 | 0.0216 | 0.0122 |
| `google/gemini-3.8-flash` | strips4 | 48 | 0.046 | 0.0911 | 0 | 7.09 | $0.00683 | 0.0458 | 0.0606 | 0.0702 | 0.0075 |

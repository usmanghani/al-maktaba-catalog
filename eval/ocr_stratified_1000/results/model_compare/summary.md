# OCR model comparison on `maktaba-ocr-stratified-1000-v1` (1000 pages)

Teacher: `claude-opus-5-6` · max_tokens 16384 · DeepSeek `reasoning_effort=none`, Gemini `reasoning_effort=low`.

| Model | Recipe | Pages | Mean CER | Mean WER | Failed | Mean s/page | $/page | ar CER | ur CER | hi CER | en CER |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `google/gemini-3.8-flash` | whole | 1000 | 0.0426 | 0.0865 | 0 | 5.24 | $0.00303 | 0.0544 | 0.037 | 0.0491 | 0.0299 |
| `google/gemini-3.5-flash-lite` | whole | 1000 | 0.0816 | 0.1343 | 2 | 2.79 | $0.00172 | 0.0738 | 0.0843 | 0.1288 | 0.0395 |
| `deepseek/deepseek-v4.1-flash-1017` | whole | 1000 | 0.1981 | 0.2525 | 30 | 3.8 | $0.00036 | 0.1246 | 0.1743 | 0.46 | 0.0334 |

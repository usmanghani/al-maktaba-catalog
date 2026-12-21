# OCR benchmark results

Generated: 2026-12-21T07:53:12Z · eval: `maktaba-ocr-benchmark-v1` · backend: openrouter

| Model | Pages | Errors | Mean CER ↓ | Mean WER ↓ | Avg $/page | Latency p50 | Latency p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `qwen/qwen3-vl-30b-a3b-instruct` | 8 | 0 | 0.2451 | 0.4414 | 0.000882 | 10.748 | 12.186 |
| `deepseek/deepseek-v4.1-flash-1214` | 8 | 0 | 0.2205 | 0.3532 | 0.001251 | 8.482 | 14.051 |
| `deepseek/deepseek-v4.1-flash-1017` | 8 | 0 | 0.1342 | 0.3329 | 0.0007 | 8.829 | 11.38 |
| `qwen/qwen3-vl-235b-a22b-instruct` | 8 | 0 | 0.2464 | 0.3961 | 0.002291 | 12.562 | 15.11 |

## Pareto frontier (cost vs mean CER)

`deepseek/deepseek-v4.1-flash-1017`

## Top two

`deepseek/deepseek-v4.1-flash-1017`, `deepseek/deepseek-v4.1-flash-1214`

Quality leader: `deepseek/deepseek-v4.1-flash-1017` · pareto cheapest: `deepseek/deepseek-v4.1-flash-1214`

## Per-language mean CER

| Model | ar | en | hi | ur |
|---|---:|---:|---:|---:|
| `qwen/qwen3-vl-30b-a3b-instruct` | 0.607 | 0.0065 | 0.0411 | 0.3258 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.2334 | 0.0061 | 0.0272 | 0.6153 |
| `deepseek/deepseek-v4.1-flash-1017` | 0.2354 | 0.0061 | 0.0382 | 0.2571 |
| `qwen/qwen3-vl-235b-a22b-instruct` | 0.3434 | 0.0061 | 0.032 | 0.6042 |

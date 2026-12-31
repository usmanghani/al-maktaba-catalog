# DeepSeek Flash 1017 OCR hill-climb

Generated 2026-12-31T02:17:07+00:00 · `deepseek/deepseek-v4.1-flash-1017` · 11 pages (`maktaba-ocr-teacher-opus56-v1`) · total observed cost $0.365

## Result

**Winner: `strips4x2_sep_psys`.** Each page is cut into 4 horizontal strips, enlarged 2x, and sent as one request per strip with the improved system prompt.

| | Baseline | Winner | Change |
|---|---:|---:|---:|
| Mean CER (3 runs) | 0.2819 | 0.1309 | −53.6% |
| Mean WER (3 runs) | 0.3168 | 0.2034 | −35.8% |
| Failed (truncated) pages | 5/33 | 0/33 | |
| Mean CER, 3 hadith scans | 0.8758 | 0.3596 | |
| Mean CER, other 8 pages | 0.0591 | 0.0451 | |
| Observed cost per page | $0.00142 | $0.00071 | |

- Most of the gain is on the three low-resolution hadith scans, where the baseline invents text or loops until it hits `max_tokens`.
- Those scans are still poor with the winner (CER 0.36; the contents-table page p63 is 0.53). It is not good enough to trust unreviewed on such pages.
- Strips do most of the work. With the default prompt they already reach 0.1375; the improved prompt takes that to 0.1309, and the run ranges overlap.
- On whole pages the improved prompt shows no clear gain (0.2740 against 0.2819).

## All variants

Truncated pages score CER = WER = 1. Ranges are per-run means; one-run rows are indicative only, since the baseline alone moved between 0.232 and 0.320.

| Variant | Description | Runs | Mean CER | Mean WER | Failed | $/page |
|---|---|---:|---:|---:|---:|---:|
| `strips4x2_sep_psys` | COMBINED: 4 strips at 2x, one request per strip, improved prompt | 3 | 0.1309 (0.127–0.137) | 0.2034 | 0/33 | 0.00071 |
| `strips4x2_sep` | 4 strips at 2x, one request per strip | 3 | 0.1375 (0.134–0.141) | 0.2107 | 0/33 | 0.00068 |
| `strips4x2_sep_psys_lang` | Combined + book-language hint | 3 | 0.1406 (0.134–0.152) | 0.2145 | 0/33 | 0.00072 |
| `strips6x2_sep_psys` | 6 strips at 2x, improved prompt | 1 | 0.1425 | 0.2139 | 0/11 | 0.00079 |
| `strips4x2_sep_psys_lang_deepinfra` | Control: combined + language hint pinned to DeepInfra fp8 | 1 | 0.1441 | 0.2182 | 0/11 | 0.00048 |
| `strips8x2_sep_psys` | 8 strips at 2x, improved prompt | 1 | 0.1551 | 0.2198 | 0/11 | 0.00083 |
| `strips4x2_joint_psys` | 4 strips at 2x, one request, improved prompt | 3 | 0.1575 (0.132–0.195) | 0.2209 | 1/33 | 0.00085 |
| `strips3x2_sep` | 3 strips at 2x, one request per strip | 1 | 0.1591 | 0.2226 | 0/11 | 0.00071 |
| `strips4x2_sep_psys_deepinfra` | Control: combined pinned to DeepInfra fp8 | 1 | 0.1736 | 0.2511 | 0/11 | 0.00046 |
| `strips6x2_sep` | 6 strips at 2x | 1 | 0.2047 | 0.2606 | 1/11 | 0.00117 |
| `strips3x2_joint` | 3 strips at 2x, one request | 1 | 0.2217 | 0.2726 | 1/11 | 0.00124 |
| `prompt_extra` | Default system prompt + extra user instruction | 1 | 0.2436 | 0.2933 | 1/11 | 0.00105 |
| `prep_x1.5` | 1.5x Lanczos upscale, whole page | 3 | 0.2697 (0.253–0.301) | 0.3083 | 4/33 | 0.00106 |
| `prompt_system` | Improved system prompt | 3 | 0.2740 (0.250–0.293) | 0.3165 | 5/33 | 0.00125 |
| `baseline` | Baseline: production recipe | 3 | 0.2819 (0.232–0.320) | 0.3168 | 5/33 | 0.00142 |
| `baseline_deepinfra` | Control: baseline pinned to DeepInfra fp8 | 1 | 0.2826 | 0.3260 | 2/11 | 0.00101 |
| `reasoning_low` | Baseline with reasoning_effort=low | 1 | 0.2942 | 0.3209 | 3/11 | 0.00246 |
| `prep_x1.5_gray_sharp` | 1.5x upscale + grayscale/contrast/unsharp | 1 | 0.3134 | 0.3456 | 1/11 | 0.00109 |
| `prep_gray_sharp` | Grayscale + autocontrast + contrast 1.2 + unsharp | 1 | 0.3357 | 0.3734 | 2/11 | 0.00177 |

## Per language (CER / WER)

`ur` is 2 clean pages plus the 3 hadith scans.

| Variant | ar | ur | hi | en |
|---|---:|---:|---:|---:|
| `strips4x2_sep_psys` | 0.1560 / 0.1828 | 0.2205 / 0.3356 | 0.0125 / 0.0941 | 0.0000 / 0.0027 |
| `strips4x2_sep` | 0.1670 / 0.1949 | 0.2300 / 0.3471 | 0.0143 / 0.0929 | 0.0000 / 0.0033 |
| `strips4x2_sep_psys_lang` | 0.1499 / 0.1754 | 0.2439 / 0.3621 | 0.0139 / 0.0963 | 0.0000 / 0.0027 |
| `strips6x2_sep_psys` | 0.1953 / 0.2179 | 0.2307 / 0.3476 | 0.0117 / 0.0881 | 0.0000 / 0.0016 |
| `strips4x2_sep_psys_lang_deepinfra` | 0.1745 / 0.2039 | 0.2412 / 0.3578 | 0.0150 / 0.1003 | 0.0000 / 0.0016 |
| `strips8x2_sep_psys` | 0.1976 / 0.2142 | 0.2577 / 0.3610 | 0.0114 / 0.0890 | 0.0000 / 0.0033 |
| `strips4x2_joint_psys` | 0.1694 / 0.2015 | 0.2726 / 0.3627 | 0.0149 / 0.1032 | 0.0000 / 0.0033 |
| `strips3x2_sep` | 0.2512 / 0.2668 | 0.2435 / 0.3455 | 0.0148 / 0.0919 | 0.0000 / 0.0016 |
| `strips4x2_sep_psys_deepinfra` | 0.1629 / 0.1801 | 0.2482 / 0.3778 | 0.1714 / 0.2530 | 0.0000 / 0.0033 |
| `strips6x2_sep` | 0.1894 / 0.2115 | 0.3703 / 0.4580 | 0.0105 / 0.0750 | 0.0000 / 0.0016 |
| `strips3x2_joint` | 0.2590 / 0.2626 | 0.3775 / 0.4514 | 0.0163 / 0.1050 | 0.0000 / 0.0033 |
| `prompt_extra` | 0.1689 / 0.1883 | 0.4597 / 0.5239 | 0.0217 / 0.1116 | 0.0000 / 0.0033 |
| `prep_x1.5` | 0.1985 / 0.2037 | 0.5055 / 0.5530 | 0.0215 / 0.1060 | 0.0000 / 0.0033 |
| `prompt_system` | 0.1658 / 0.1852 | 0.5283 / 0.5790 | 0.0207 / 0.1047 | 0.0000 / 0.0033 |
| `baseline` | 0.1995 / 0.2140 | 0.5323 / 0.5671 | 0.0200 / 0.1072 | 0.0000 / 0.0033 |
| `baseline_deepinfra` | 0.1719 / 0.2016 | 0.5443 / 0.5918 | 0.0214 / 0.1088 | 0.0000 / 0.0033 |
| `reasoning_low` | 0.0871 / 0.1097 | 0.6040 / 0.6156 | 0.0209 / 0.1116 | 0.0000 / 0.0048 |
| `prep_x1.5_gray_sharp` | 0.2898 / 0.2902 | 0.5642 / 0.5999 | 0.0235 / 0.1079 | 0.0000 / 0.0033 |
| `prep_gray_sharp` | 0.3072 / 0.3534 | 0.5937 / 0.6208 | 0.0547 / 0.1451 | 0.0000 / 0.0033 |

## Per page (mean of 3 runs, CER / WER)

| Page | Baseline | Winner |
|---|---:|---:|
| ar_01 | 0.0481 / 0.0645 | 0.0216 / 0.0500 |
| ar_02 | 0.3509 / 0.3635 | 0.2904 / 0.3156 |
| ur_01 | 0.0143 / 0.0455 | 0.0073 / 0.0406 |
| ur_02 | 0.0197 / 0.0879 | 0.0162 / 0.0872 |
| hi_01 | 0.0281 / 0.1679 | 0.0171 / 0.1378 |
| hi_02 | 0.0119 / 0.0466 | 0.0079 / 0.0503 |
| en_01 | 0.0000 / 0.0066 | 0.0000 / 0.0055 |
| en_02 | 0.0000 / 0.0000 | 0.0000 / 0.0000 |
| hadith_28758_p26 | 1.0000 / 1.0000 | 0.2505 / 0.4219 |
| hadith_28758_p36 | 0.7110 / 0.7739 | 0.2986 / 0.4384 |
| hadith_28758_p63 | 0.9163 / 0.9281 | 0.5297 / 0.6898 |

## Post-processing

| Variant | Raw CER | NFC + whitespace + URL lines | Same + Urdu code-point fold |
|---|---:|---:|---:|
| `baseline` | 0.2819 | 0.2803 | 0.2822 |
| `strips4x2_sep` | 0.1375 | 0.1351 | 0.1364 |
| `strips4x2_sep_psys` | 0.1309 | 0.1309 | 0.1328 |

The scorer already applies NFKC and ignores whitespace, so only URL-line removal can change the score. It does nothing for the winner, whose prompt already omits those lines. Folding Arabic code points to Urdu ones made every row above worse than the plain clean-up.

## Winning recipe

- **Model:** `deepseek/deepseek-v4.1-flash-1017` on OpenRouter, default routing
- **Parameters:** `temperature=0`, `max_tokens=16384`, `reasoning_effort="none"`, image `detail="high"`
- **Preprocessing:** 4 strips, cut at the lowest-detail row near each quarter of the height, no overlap, 2x Lanczos, JPEG quality 92, colour kept
- **Requests:** one per strip, user text `Transcribe this page image.`; join the outputs with a newline, dropping `[BLANK]` and `[UNREADABLE]` strips
- **Post-processing:** optional `clean()` (NFC, collapse whitespace, drop URL-only lines); no effect on this score
- **System prompt:**

```text
You are a meticulous OCR engine for scanned book pages in Arabic, Urdu, Persian, Hindi and English. Produce a verbatim, character-for-character transcription of the text printed on the page.

Rules:
1. Keep the original language and script. Never translate, transliterate, summarize, modernize, complete, or comment.
2. Copy what is printed, not what you expect. Do not correct spelling, grammar, spacing or punctuation, and do not replace a printed quotation or hadith with its well-known wording.
3. Keep every line break as printed. Include headings, page numbers, verse markers, footnote markers, footnotes and running headers/footers, each where it appears on the page.
4. Keep all diacritics (harakat, shadda, tanwin, nukta, matras, chandrabindu) and the digits in the form printed (Arabic-Indic, Extended Arabic-Indic, Devanagari or Latin).
5. Reading order: top to bottom. Where a passage is set in parallel columns, transcribe one whole column before starting the next; never interleave lines from different columns. For Arabic, Urdu and Persian pages take the right column first, then the left. After a multi-column passage, continue with the full-width text below it.
6. Tables and tables of contents: one printed row per line, cells separated by a tab, in reading order. If a table is set in two side-by-side halves, finish the right half before the left half.
7. Omit overlaid website watermarks and website URL lines that were stamped on the scan and are not part of the book. Omit background watermarks, logos and ornaments.
8. Each piece of text appears exactly once. Do not repeat lines.

Output only the transcription as plain text, without Markdown or code fences. If the page is blank return [BLANK]; if it is unreadable return [UNREADABLE].
```

Strip cutter and clean-up (the full harness is in `hillclimb.json` under `code`):

```python
def strips(path, mode):
    """Cut page into N horizontal strips at low-detail rows (no overlap), Lanczos upscale each."""
    n = int(re.search(r'strips(\d)', mode).group(1)); f = float(re.search(r'x(\d\.\d+)', mode).group(1))
    path = Path(path); im = Image.open(path).convert('RGB'); h = im.height
    e = im.convert('L').filter(ImageFilter.FIND_EDGES).crop((5, 0, im.width-5, h)).resize((1, h), Image.BOX)
    row = list(e.getdata()); sm = [sum(row[max(0,y-3):y+4])/len(row[max(0,y-3):y+4]) for y in range(h)]
    cuts = [0]
    for i in range(1, n):
        c = h*i//n; w = int(h*0.25/n)
        cuts.append(min(range(c-w, c+w), key=lambda y: (sm[y], abs(y-c))))
    cuts.append(h); out = []
    for i in range(n):
        o = Path('/tmp/ocrhc/img')/mode/f'{path.stem}_{i}.jpg'
        if not o.exists():
            o.parent.mkdir(parents=True, exist_ok=True)
            t = im.crop((0, cuts[i], im.width, cuts[i+1])); t = t.resize((round(t.width*f), round(t.height*f)), Image.LANCZOS)
            tmp = o.with_suffix(f'.{threading.get_ident()}.tmp'); t.save(tmp, 'JPEG', quality=92); tmp.replace(o)
        out.append(o)
    return out

import re, unicodedata
URL_LINE = re.compile(r'^[\W_]*(?:https?://\S+|www\.\S+|(?:[a-z0-9-]+\.)+(?:org|com|net|info|pk)(?:/\S*)?)[\W_]*$', re.I)
def clean(t):
    """NFC, collapse horizontal whitespace, drop URL-only (watermark) lines; e-mail lines are kept."""
    out = []
    for l in unicodedata.normalize('NFC', t).split('\n'):
        l = re.sub(r'[ \u00a0]+', ' ', re.sub(r' *\t *', '\t', l)).strip(' ')
        if l and URL_LINE.match(l): continue
        out.append(l)
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)).strip()
```

## Limits

- The prompt and strip count were chosen on the same 11 pages used for scoring, with no held-out set. Check the recipe on unseen pages before rollout.
- References are a teacher model's output, not human ground truth. The teacher marked some cover text on `ar_02` and some hadith readings as uncertain.
- OpenRouter spread the calls over many providers, which adds noise. With DeepInfra pinned (one run each), CER went from 0.2826 to 0.1736.
- In that pinned run, one Hindi strip came back in Urdu script (`hi_02` CER 0.326). A book-language hint did not improve the 3-run mean (0.1406). Check each strip's script before accepting it.
- Strips can split side-by-side columns, so column order suffers on `ar_02`, p36 and p63.
- An `[UNREADABLE]` strip is dropped silently by this harness; production code should flag it. No strip returned it in these runs.

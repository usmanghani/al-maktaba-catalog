import json
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = "Mozilla/5.0 (compatible; AlMaktabaAlBasiqa/1.0; +https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/)"


def get(url, tries=3, timeout=40):
    for i in range(tries):
        try:
            req = urllib.request.Request(urllib.parse.quote(url, safe=":/?&=%#+,;@!$*'()"),
                                         headers={"User-Agent": UA, "Accept-Language": "ur,ar,en"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            if i == tries - 1:
                print(f"    fetch failed: {url}: {e}")
                return ""
            time.sleep(2 * (i + 1))
    return ""


def sitemap_locs(xml):
    return [u.strip() for u in re.findall(r"<loc>\s*([^<]+?)\s*</loc>", xml)]


def json_ld(page, type_name="Book"):
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == type_name:
                return item
    return None


def pmap(fn, items, workers=8):
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))

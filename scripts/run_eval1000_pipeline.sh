#!/usr/bin/env bash
# End-to-end 1,000-page Opus-labeled OCR eval set pipeline:
#   1. Build stratified 1,000-page manifest + page JPEGs (resumable)
#   2. Label with claude-opus-5-6 via harness Anthropic OAuth (resumable, checkpoints)
#   3. Upload images/refs/bundle to S3 + import into Maktaba live EvalStore
#   4. Download bundle on DreamHost + import into Alahazratnetwork live EvalStore
set -euo pipefail
cd /data/work/al-maktaba-catalog

echo "[1/4] Building 1,000-page manifest and page images..."
python3.12 scripts/build_stratified_1000.py

echo "[2/4] Labeling pages with claude-opus-5-6..."
python3.12 scripts/teacher_opus_eval.py \
  --manifest eval/ocr_stratified_1000/manifest.json \
  --workers 4 --max-tokens 16384 --attempts 10 --checkpoint-every 20

echo "[3/4] Publishing to S3 and importing into Maktaba EvalStore..."
python3.12 scripts/publish_eval1000.py

echo "[4/4] Importing into Alahazratnetwork live EvalStore on DreamHost..."
BUNDLE_URL=$(cat /data/maktaba/eval1000_bundle_url.txt)
export SSH_ASKPASS=/home/ec2-user/.config/alahazrat-chat/askpass.sh
export SSH_ASKPASS_REQUIRE=force
export DISPLAY=:0
SSH_OPTS=(-o ConnectTimeout=25 -o PreferredAuthentications=password,keyboard-interactive -o PubkeyAuthentication=no)
REMOTE="wp_n7efp3@dp-69043026b6.dreamhostps.com"

setsid -w ssh "${SSH_OPTS[@]}" "$REMOTE" 'cat > ~/alahazrat-chat/scripts/publish_eval1000.py.tmp && mv ~/alahazrat-chat/scripts/publish_eval1000.py.tmp ~/alahazrat-chat/scripts/publish_eval1000.py' < scripts/publish_eval1000.py
setsid -w ssh "${SSH_OPTS[@]}" "$REMOTE" 'cat > ~/alahazrat-chat/maktaba/eval_store.py.tmp && mv ~/alahazrat-chat/maktaba/eval_store.py.tmp ~/alahazrat-chat/maktaba/eval_store.py' < maktaba/eval_store.py
setsid -w ssh "${SSH_OPTS[@]}" "$REMOTE" "curl -fsSL -m 900 '$BUNDLE_URL' -o /tmp/eval1000_bundle.tar && rm -rf /tmp/eval1000_import && mkdir -p /tmp/eval1000_import && tar -xf /tmp/eval1000_bundle.tar -C /tmp/eval1000_import && python3 ~/alahazrat-chat/scripts/publish_eval1000.py --import-only --bundle-dir /tmp/eval1000_import --store-dir /home/wp_n7efp3/ocr-eval --image-base-url 'https://www.alahazratnetwork.org/ocr-viewer/eval_api.php?route=images' && rm -rf /tmp/eval1000_bundle.tar /tmp/eval1000_import"

echo "Pipeline complete: 1,000-page set labeled, published to S3, and live on both Maktaba and Alahazratnetwork."

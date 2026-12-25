# Root disk monitoring, reclamation, and migration plan

## What belongs where

- `/data` is the 50 GB EBS data volume holding catalog/library DBs, S3 caches/tmp, audio, Meilisearch index, work repos, agentfs, and swap.
- `/` is the 8 GB root volume holding OS packages, `/home/ec2-user/.omp`, `.local`, logs, and small configs.

## Candidate moves from root to /data (do when actioned)

1. **OMP caches/sessions:** `/home/ec2-user/.omp` (models DB, blobs, session history) can be moved to `/data/omp` and symlinked after stopping OMP; largest reclaim candidate.
2. **OMP browser/runtime cache:** `/home/ec2-user/.o2`, pip/npm caches, and large tool logs.
3. **Systemd journal:** cap with `SystemMaxUse=200M` or move to `/data/var/log/journal`.
4. **Temporary downloads / test artifacts:** `/tmp`, `/var/tmp`, old build dirs under `/data/work` (already on /data).
5. **Unused OS packages / caches:** `dnf clean all`, old kernels, extra language toolchains.
6. **Move `/home/ec2-user` data-heavy subdirs** selectively; avoid moving `/etc`, auth configs.

Monitoring is included in `omp-housekeeping.timer`: report includes `/` and `/data` usage and warns when `/` reaches 85%.

## Rebuild / migrate to 50 GB root + 250 GB data

1. **Freeze writers:** stop ingest, OCR, Meilisearch, podcast, queue producer/recovery/watchdog and sync dotfiles.
2. **Consistency snapshot:** `systemctl stop` services; use SQLite `.backup` for catalog/library/queue; copy `/data/maktaba`, `/data/agentfs`, `/data/work`, `/data/meilisearch` and key configs to S3 or a snapshot volume.
3. **Capture state:** list systemd units, secrets, Tailscale/cloudflared config, crontab/timers, agentfs S3 bucket, dotfiles repo, and IAM role policies.
4. **Launch target instance** (same region/AZ preferred) with 50 GB gp3 root and 250 GB gp3 data volume; attach agentfs S3 permissions and same security group rules.
5. **Restore `/data`** from snapshot; restore systemd units, `/etc/systemd/system`, secrets with mode 600, OMP config, dotfiles, and browser/tool caches as needed.
6. **Reinstall runtime dependencies:** Python 3.12, awscli, rclone, cloudflared, tailscale, Meilisearch binary, omp binary/plugins, omp-telegram binary, Xvfb/TigerVNC, fonts.
7. **Validate:** `curl /api/health`, `/api/chat`, Meilisearch health, queue stats, library counts, podcast files, auth gate; run tests.
8. **Cut over DNS/IP** by reassigning the Elastic IP or updating the tunnel/SG; keep old volume snapshot until verified.

Never shrink or resize the root filesystem in place without a tested snapshot; prefer a new volume/instance migration.

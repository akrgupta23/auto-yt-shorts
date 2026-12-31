#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock
cd /data/data/com.termux/files/home/auto-yt-shorts || exit 1
set -a; source secrets.env; set +a
echo "=== time.py started: $(date) ===" >> time.log
/data/data/com.termux/files/usr/bin/python3 time.py >> time.log 2>&1
echo "=== time.py finished: $(date) ===" >> time.log
termux-wake-unlock

#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock
cd /data/data/com.termux/files/home/auto-yt-shorts || exit 1
source secrets.env
echo "=== vid.py started: $(date) ===" >> vid.log
/data/data/com.termux/files/usr/bin/python3 vid.py >> vid.log 2>&1
echo "=== vid.py finished: $(date) ===" >> vid.log
termux-wake-unlock

#!/data/data/com.termux/files/usr/bin/bash
termux-wake-lock
cd /data/data/com.termux/files/home/auto-yt-shorts || exit 1
source secrets.env
echo "=== Run started: $(date) ===" >> cron.log
/data/data/com.termux/files/usr/bin/python main.py >> cron.log 2>&1
echo "=== Run finished: $(date) ===" >> cron.log
termux-wake-unlock

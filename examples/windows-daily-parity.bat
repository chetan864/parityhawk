@echo off
REM Windows Task Scheduler: run every pair file once a day.
REM 1. Save this file, e.g. C:\parity\daily.bat
REM 2. Task Scheduler > Create Basic Task > Daily > Start a program > C:\parity\daily.bat
REM Passwords: set them as Windows user environment variables (System Properties >
REM Environment Variables), never inside this file.
for /f %%d in ('powershell -NoProfile -Command "(Get-Date).AddDays(-1).ToString(\"yyyy-MM-dd\")"') do set RUN_DATE=%%d
py -m parityhawk run-all C:\parity\pairs --out C:\parity\reports\%RUN_DATE%
REM Optional retention: delete reports older than 180 days. Remove REM to turn it on.
REM py -m parityhawk purge C:\parity\reports --older-than 180 --yes

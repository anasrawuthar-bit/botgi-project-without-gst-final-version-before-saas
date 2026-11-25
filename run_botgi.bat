@echo off
title BOTGI Desk & WhatsApp Bridge Runner
echo ========================================================
echo   Starting BOTGI Service Desk & WhatsApp Bridge...
echo ========================================================

:: 1. Start WhatsApp Bridge in background
echo Starting WhatsApp Bridge on port 3001...
start "WhatsApp Bridge" /min cmd /c "cd /d %~dp0whatsapp_bridge && node server.js"

:: 2. Start Django Application Server on port 3000
echo Starting BOTGI Web Application on port 3000...
python manage.py runserver 0.0.0.0:3000

pause

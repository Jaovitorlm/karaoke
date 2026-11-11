@echo off
rem Karaoke com acesso de fora: servidor + endereco na internet (tunel HTTPS) para a TV e os celulares.
rem O endereco aparece nesta janela e no botao "QR code" do app (http://127.0.0.1:8000).
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" -m app.main --festa
pause

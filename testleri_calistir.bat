@echo off
rem Birim + entegrasyon testleri, ardindan stres ve kaos testleri.
set VENV=%USERPROFILE%\.saat-karsilastirma\venv-unified
cd /d "%~dp0"
set MOCK_SCRAPER=true
set PY=python
if exist "%VENV%\Scripts\python.exe" set PY=%VENV%\Scripts\python.exe
"%PY%" -m unittest discover -s tests -t . -v || exit /b 1
"%PY%" -m stress.chaos_test || exit /b 1
"%PY%" -m stress.stress_test --refs 240 --retailers 12 || exit /b 1

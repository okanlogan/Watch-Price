@echo off
rem Sanal ortam yoksa kurar, uygulamayi baslatir.
rem Not: Eski surumden farkli bir sanal ortam kullanir (venv-unified); eski uygulama etkilenmez.
set VENV=%USERPROFILE%\.saat-karsilastirma\venv-unified
cd /d "%~dp0"
if not exist "%VENV%\Scripts\python.exe" (
    python -m venv "%VENV%"
    "%VENV%\Scripts\python.exe" -m pip install -q -r requirements.txt
)
"%VENV%\Scripts\python.exe" -m saat

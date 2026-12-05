@echo off
rem Tek dosyalik uygulamayi uretir: dist\SaatKarsilastirma.exe
rem Ara dosyalar OneDrive disinda tutulur.
set HOME_DIR=%USERPROFILE%\.saat-karsilastirma
set VENV=%HOME_DIR%\venv-unified
cd /d "%~dp0"
if not exist "%VENV%\Scripts\python.exe" (
    python -m venv "%VENV%"
    "%VENV%\Scripts\python.exe" -m pip install -q -r requirements.txt
)
"%VENV%\Scripts\python.exe" packaging\make_icon.py || exit /b 1
"%VENV%\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name SaatKarsilastirma --icon "%~dp0packaging\saat.ico" ^
    --workpath "%HOME_DIR%\build-unified" --specpath "%HOME_DIR%\build-unified" --distpath dist ^
    --add-data "%~dp0saat\web\templates;saat\web\templates" ^
    --add-data "%~dp0saat\web\static;saat\web\static" ^
    --add-data "%~dp0saat\data;saat\data" ^
    --collect-all webview --collect-all clr_loader --collect-all pythonnet ^
    uygulama.py

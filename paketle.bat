@echo off
rem Tek dosyalik uygulamayi uretir: dist\SaatKarsilastirma.exe
rem Ara dosyalar OneDrive disinda tutulur.
set "HOME_DIR=%USERPROFILE%\.saat-karsilastirma"
set "VENV=%HOME_DIR%\venv-unified"
cd /d "%~dp0"
rem Sanal ortam ve calisma zamani paketleri baslat.bat ile ayni yoldan kurulur (yarim kurulum onarilir).
call "%~dp0baslat.bat" --kurulum || exit /b 1
"%VENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements-build.txt || goto :hata
"%VENV%\Scripts\python.exe" packaging\make_icon.py || goto :hata
"%VENV%\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name SaatKarsilastirma --icon "%~dp0packaging\saat.ico" ^
    --workpath "%HOME_DIR%\build-unified" --specpath "%HOME_DIR%\build-unified" --distpath dist ^
    --add-data "%~dp0saat\web\templates;saat\web\templates" ^
    --add-data "%~dp0saat\web\static;saat\web\static" ^
    --add-data "%~dp0saat\data;saat\data" ^
    --collect-all webview --collect-all clr_loader --collect-all pythonnet ^
    uygulama.py
if errorlevel 1 goto :hata
echo.
echo  Hazir: %~dp0dist\SaatKarsilastirma.exe
pause
exit /b 0

:hata
echo.
echo  HATA: paketleme basarisiz. Ayrintilar yukarida.
pause
exit /b 1

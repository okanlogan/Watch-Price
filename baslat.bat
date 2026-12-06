@echo off
setlocal EnableExtensions
rem ===========================================================================
rem  Saat Karsilastirma - baslatici. Gezginden cift tiklayarak calistirilir.
rem   1. Calisma klasorunu bu dosyanin klasoru yapar.
rem   2. Sanal ortam yoksa kurar: %USERPROFILE%\.saat-karsilastirma\venv-unified
rem      (OneDrive disinda; esitleme binlerce paket dosyasini tasimasin diye).
rem   3. Paketler eksikse ya da requirements.txt degistiyse kurar. Yarida kalan
rem      kurulum bir sonraki acilista kendiliginden tamamlanir.
rem   4. Uygulamayi kendi penceresinde acar ve bu konsolu kapatir.
rem  Herhangi bir adim basarisiz olursa pencere kapanmaz: hata yazilir, tusa basilmasi beklenir.
rem  "baslat.bat --kurulum" yalnizca 1-3. adimlari yapar (paketle.bat kullanir).
rem ===========================================================================
cd /d "%~dp0"
title Saat Karsilastirma
set "HOME_DIR=%USERPROFILE%\.saat-karsilastirma"
set "VENV=%HOME_DIR%\venv-unified"
set "VPY=%VENV%\Scripts\python.exe"
set "VPYW=%VENV%\Scripts\pythonw.exe"
set "STAMP=%VENV%\kurulum-tamam.txt"

if not exist "saat\__init__.py" (
    set "MSG=Uygulama dosyalari bulunamadi. baslat.bat proje klasorunun icinde olmali: %~dp0"
    goto :hata
)
if exist "%VPY%" goto :paketler

call :python_bul
if errorlevel 1 goto :hata
echo [1/3] Sanal ortam olusturuluyor: %VENV%
if not exist "%HOME_DIR%" mkdir "%HOME_DIR%"
%BASE_PY% -m venv "%VENV%"
if errorlevel 1 (
    set "MSG=Sanal ortam olusturulamadi."
    goto :hata
)

:paketler
fc /b "requirements.txt" "%STAMP%" >nul 2>&1
if not errorlevel 1 goto :kontrol
echo [2/3] Paketler kuruluyor. Ilk acilista 1-3 dakika surer; lutfen pencereyi kapatmayin...
del "%STAMP%" >nul 2>&1
"%VPY%" -m pip install --disable-pip-version-check --progress-bar off -r requirements.txt
if errorlevel 1 (
    set "MSG=Paketler kurulamadi. Internet baglantisini denetleyip baslat.bat'i yeniden calistirin."
    goto :hata
)
copy /y "requirements.txt" "%STAMP%" >nul

:kontrol
if /i "%~1"=="--kurulum" exit /b 0
echo [3/3] Uygulama aciliyor...
"%VPY%" -c "import saat.desktop, webview"
if errorlevel 1 (
    del "%STAMP%" >nul 2>&1
    set "MSG=Uygulama yuklenemedi; paketler bir sonraki acilista yeniden kurulacak. Hata yukarida."
    goto :hata
)
rem pythonw: konsolsuz calisir. Sonraki hatalari uygulama kendisi mesaj kutusuyla gosterir
rem ve %USERPROFILE%\.saat-karsilastirma\uygulama.log dosyasina yazar.
start "" "%VPYW%" -m saat
if errorlevel 1 (
    set "MSG=Uygulama baslatilamadi."
    goto :hata
)
exit /b 0

:python_bul
rem Python 3.11+ gerekir. Once "py" baslaticisi, sonra PATH'teki python denenir.
rem (Microsoft Store'un sahte python.exe kisayolu surum denetiminden gecemez.)
set "SURUM_DENETIMI=import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
py -3 -c "%SURUM_DENETIMI%" >nul 2>&1
if not errorlevel 1 (
    set "BASE_PY=py -3"
    exit /b 0
)
python -c "%SURUM_DENETIMI%" >nul 2>&1
if not errorlevel 1 (
    set "BASE_PY=python"
    exit /b 0
)
set "MSG=Python 3.11 veya ustu bulunamadi. https://www.python.org/downloads/ adresinden kurun (kurulumda 'Add python.exe to PATH' isaretli olsun)."
exit /b 1

:hata
echo.
echo  HATA: %MSG%
echo.
echo  Uygulama gunlugu: %HOME_DIR%\uygulama.log
echo.
pause
exit /b 1

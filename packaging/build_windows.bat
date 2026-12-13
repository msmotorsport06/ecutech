@echo off
REM Build local d'ECUTech pour Windows.
REM Prerequis : Python 3.11+ (coche "Add to PATH") et, pour l'installeur, Inno Setup.
REM Usage : double-cliquez ce fichier, ou lancez-le depuis une invite de commandes.

setlocal
cd /d "%~dp0\.."

echo === Installation des dependances ===
python -m pip install --upgrade pip || goto :err
python -m pip install . pyinstaller || goto :err

echo === Compilation de l'executable (PyInstaller) ===
cd packaging
python -m PyInstaller --clean --noconfirm ecutech.spec || goto :err

echo.
echo Executable portable cree : packaging\dist\ECUTech.exe
echo.

where ISCC >nul 2>nul
if %errorlevel%==0 (
  echo === Creation de l'installeur (Inno Setup) ===
  for /f "tokens=2 delims== " %%v in ('findstr /c:"__version__" ..\ecutech\__init__.py') do set VER=%%~v
  ISCC /DMyAppVersion=0.1.0 ecutech.iss || goto :err
  echo Installeur cree : packaging\Output\ECUTech-Setup.exe
) else (
  echo Inno Setup absent : installeur non cree. Vous pouvez distribuer dist\ECUTech.exe tel quel.
)

echo.
echo === Termine ===
pause
exit /b 0

:err
echo.
echo *** Echec du build. Verifiez les messages ci-dessus. ***
pause
exit /b 1

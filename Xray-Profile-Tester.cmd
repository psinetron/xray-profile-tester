@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "status=1"
pushd "%~dp0" || goto :badfolder
if not exist "xray_profile_tester\__main__.py" goto :incomplete
set "cpu=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "cpu=%PROCESSOR_ARCHITEW6432%"
set "arch="
if /i "%cpu%"=="AMD64" set "arch=amd64"
if /i "%cpu%"=="ARM64" set "arch=arm64"
if /i "%cpu%"=="x86" set "arch=win32"
set "pyver="
set "expected="
if not exist "tools\windows-python.ini" goto :incomplete
for /f "tokens=1,2 delims==" %%A in (tools\windows-python.ini) do (
    if "%%A"=="version" set "pyver=%%B"
    if "%%A"=="%arch%" set "expected=%%B"
)
if not defined pyver goto :incomplete
set "runtime=bin\python-%pyver%-%arch%"
set "launcher=import os,runpy,sys; sys.path.append(os.getcwd()); runpy.run_module('xray_profile_tester',run_name='__main__')"
if exist "%runtime%\python.exe" goto :portable
set "pythonPath="
for /f "delims=" %%P in ('where.exe python.exe 2^>nul ^| findstr.exe /i /v /l "WindowsApps"') do if not defined pythonPath set "pythonPath=%%P"
if not defined pythonPath goto :tryPy
"%pythonPath%" -I -c "import sys; sys.exit(sys.version_info < (3,13))" >nul 2>&1
if errorlevel 1 goto :tryPy
"%pythonPath%" -I -X utf8 -c "%launcher%"
goto :result

:tryPy
where.exe py.exe >nul 2>&1 || goto :bootstrap
py.exe -3 -I -c "import sys; sys.exit(sys.version_info < (3,13))" >nul 2>&1
if errorlevel 1 goto :bootstrap
py.exe -3 -I -X utf8 -c "%launcher%"
goto :result

:bootstrap
if not defined expected goto :needPython
echo Для работы нужен Python 3.13 или новее.
echo Можно скачать Python %pyver% с python.org в папку bin рядом с программой.
echo Системные настройки не изменятся.
choice.exe /C 10 /N /M "1 — скачать, 0 — выход "
if errorlevel 2 goto :cancel
if not errorlevel 1 goto :cancel
if not exist "bin\" mkdir "bin"
set "stage=bin\.python-%RANDOM%-%RANDOM%"
mkdir "%stage%" || goto :needPython
set "archive=%stage%\python.zip"
curl.exe -q --fail --location --proto "=https" --proto-redir "=https" --connect-timeout 15 --max-time 240 --max-filesize 20971520 --output "%archive%" "https://www.python.org/ftp/python/%pyver%/python-%pyver%-embed-%arch%.zip"
if errorlevel 1 goto :failed
powershell.exe -NoLogo -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; if ((Get-FileHash -LiteralPath $env:archive -Algorithm SHA256).Hash -ne $env:expected) { throw 'SHA-256 mismatch' }; Expand-Archive -LiteralPath $env:archive -DestinationPath (Join-Path $env:stage 'runtime'); [IO.Directory]::Move((Join-Path $env:stage 'runtime'),$env:runtime)"
if errorlevel 1 goto :failed
del /q "%archive%"
rmdir "%stage%"
:portable
"%runtime%\python.exe" -I -X utf8 -c "%launcher%"
:result
set "status=%errorlevel%"
goto :done
:failed
echo Загрузка или проверка Python не удалась. Временная папка — %stage%
:needPython
echo Установите Python 3.13 или новее с https://www.python.org/downloads/windows/ и повторите запуск.
goto :done
:incomplete
echo Распакуйте весь архив в отдельную папку и откройте Xray-Profile-Tester.cmd из неё.
goto :done
:cancel
set "status=0"
:done
popd
goto :finish
:badfolder
echo Не удалось открыть папку проекта.
:finish
if not defined XRAY_TESTER_NO_PAUSE pause
exit /b %status%

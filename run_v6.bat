@echo off
setlocal
cd /d "%~dp0"
if "%~1"=="" (
  python Butterfly_DOA_V6.py --live
) else (
  python Butterfly_DOA_V6.py %*
)
endlocal

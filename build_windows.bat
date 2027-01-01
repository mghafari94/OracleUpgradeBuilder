@echo off
cd /d "%~dp0"
if not defined PYTHON set "PYTHON=py"
%PYTHON% -m pip install -r requirements.txt pyinstaller || exit /b 1
%PYTHON% -m PyInstaller --noconfirm --clean --onefile --windowed --name OracleUpgradeBuilder --add-data "oub\precheck_upgrade.sh;oub" run.py || exit /b 1
start "" /wait dist\OracleUpgradeBuilder.exe --self-check "%~dp0build\selfcheck.txt" || (type build\selfcheck.txt & exit /b 1)
type build\selfcheck.txt
rem "start" does not reliably pass the exit code on: the result file is what counts
findstr /b /c:"OK " build\selfcheck.txt >nul || (echo SELF CHECK FAILED & exit /b 1)
echo.
echo Built dist\OracleUpgradeBuilder.exe

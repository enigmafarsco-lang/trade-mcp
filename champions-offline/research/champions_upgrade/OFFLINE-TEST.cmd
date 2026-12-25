@echo off
REM One-click offline champions test for Windows + MetaTrader 5 (Alpari).
REM Read-only: copies price history and replays it. NEVER trades. ORDERS=0.
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found. Install Python 3.10+ from https://www.python.org/downloads/
  echo         During install, check "Add python.exe to PATH". Then run this file again.
  pause
  exit /b 1
)

python -c "import MetaTrader5, numpy" 2>nul
if errorlevel 1 (
  echo Installing MetaTrader5 + numpy ...
  python -m pip install MetaTrader5 numpy
)

echo.
echo === Step 1: export ~1 year of gold M1 history from your MT5 ===
echo Make sure MT5 is open and logged into your Alpari account.
python export_mt5_data.py --days 365 --out alpari_gold_m1.csv.gz
if errorlevel 1 (
  echo.
  echo [ERROR] Export failed. Read the message above.
  echo If you have several gold symbols, run manually:
  echo    python export_mt5_data.py --days 365 --symbol YOUR_SYMBOL
  pause
  exit /b 1
)

echo.
echo === Step 2: offline replay test (baseline vs pyramid_1r) ===
python run_offline_test.py --data alpari_gold_m1.csv.gz

echo.
echo ============================================================
echo  Copy ALL lines between the === markers back to the chat.
echo  Full detail is also saved in offline_result.json
echo ============================================================
pause

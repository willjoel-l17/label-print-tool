@echo off
chcp 65001 >nul 2>&1
setlocal EnableExtensions
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [error] 环境还没准备好，请先双击「标签打印.bat」。
  pause
  exit /b 1
)

rem 版本号只有一个来源：version.py。打包名自动跟着走。
rem 不用 for /f 抓 stdout（cmd 会把里面的双引号吃掉），落临时文件再 set /p 更稳。
".venv\Scripts\python.exe" -c "import version;print(version.VERSION,end='')" > "%~dp0build_ver.txt" 2>nul
set /p VER=<"%~dp0build_ver.txt"
del "%~dp0build_ver.txt" >nul 2>&1
if "%VER%"=="" (
  echo [error] 读不到 version.py 里的 VERSION。
  pause
  exit /b 1
)
set "APPNAME=自动裁剪标签打印工具_v%VER%"

echo [1/2] 确认 PyInstaller ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --quiet pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple

echo [2/2] 打包 %APPNAME% ...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --onefile --windowed ^
  --name "%APPNAME%" --icon "%~dp0app.ico" ^
  --add-data "%~dp0app.ico;." --add-data "%~dp0app_icon.png;." ^
  --distpath dist --workpath build_tmp --specpath build_tmp gui_entry.py
if errorlevel 1 (
  echo [error] 打包失败。
  pause
  exit /b 1
)

copy /y "dist\%APPNAME%.exe" "%APPNAME%.exe" >nul
echo.
echo 完成：%APPNAME%.exe
pause

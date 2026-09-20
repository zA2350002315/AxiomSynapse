@echo off
REM 构建 ax.exe
cd /d %~dp0

echo [1/3] 清理旧构建...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [2/3] PyInstaller 打包...
.\.venv\Scripts\pyinstaller.exe ax.spec --clean --noconfirm

echo [3/3] 完成！
echo 输出: dist\ax.exe
echo.
echo 用法:
echo   dist\ax.exe "帮我写一个 Python 爬虫"
echo   dist\ax.exe
pause

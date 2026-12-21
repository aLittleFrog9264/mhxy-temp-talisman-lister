@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else if exist "D:\HappyToolbox\.venv\Scripts\python.exe" (
    set "PY=D:\HappyToolbox\.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

echo === 1/4 清理旧产物 ===
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo === 2/4 PyInstaller 打包（绿色文件夹版，资源内嵌到 _internal）===
"%PY%" -m PyInstaller --noconfirm CharmToolbox.spec
if errorlevel 1 (
    echo [错误] 打包失败
    pause
    exit /b 1
)

echo === 3/4 清理运行期杂项 / 带上已录制宏与说明 ===
if exist "dist\摆符助手\logs" rmdir /s /q "dist\摆符助手\logs"
if exist "dist\摆符助手\charm_icons" rmdir /s /q "dist\摆符助手\charm_icons"
if exist "dist\摆符助手\config.json" del /q "dist\摆符助手\config.json"
if exist "macros" (
    if exist "dist\摆符助手\macros" rmdir /s /q "dist\摆符助手\macros"
    xcopy /E /I /Y /Q "macros" "dist\摆符助手\macros" >nul
)
copy /Y "README.md" "dist\摆符助手\使用说明.md" >nul
copy /Y "DISCLAIMER.md" "dist\摆符助手\DISCLAIMER.md" >nul
copy /Y "LICENSE" "dist\摆符助手\LICENSE" >nul
copy /Y "启动.bat" "dist\摆符助手\启动.bat" >nul

echo === 4/4 压缩发布包 ===
"%PY%" -c "import shutil; shutil.make_archive('CharmToolbox-v1.1.1-win64', 'zip', root_dir='dist', base_dir='摆符助手')"
if errorlevel 1 (
    echo [警告] zip 压缩失败，可直接使用 dist\摆符助手 文件夹
)

echo.
echo 打包完成：
echo   dist\摆符助手\摆符助手.exe  （整个文件夹拷走即可）
echo   CharmToolbox-v1.1.1-win64.zip
pause

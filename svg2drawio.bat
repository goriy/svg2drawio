@echo off
setlocal
chcp 65001 >nul

rem 检查是否有参数传入
if "%~1"=="" (
    echo ============================================================
    echo   svg2drawio - SVG 转 Draw.io 命令行工具
    echo ============================================================
    echo 用法:
    echo   svg2drawio.bat ^<SVG文件或目录^> [-o 输出目录] [--format both^|drawio^|svg]
    echo.
    echo 提示: 您也可以直接将 .svg 文件拖拽到本 bat 脚本图标上自动转换!
    echo ============================================================
    pause
    exit /b 1
)

python "%~dp0svg2drawio.py" %*
if errorlevel 1 (
    echo.
    echo [错误] 转换过程中出现错误。
    pause
    exit /b %errorlevel%
)

endlocal

@echo off
chcp 65001 >nul
echo ============================================
echo   USB 有线副屏 - 虚拟扩展屏一键开关
echo ============================================
echo   [1] 开启虚拟扩展副屏 (扩展模式)
echo   [2] 关闭虚拟扩展副屏 (仅主屏，不用平板时推荐)
echo   [3] 重载分辨率配置 (应用 vdd_settings.xml)
echo ============================================
set /p choice=请输入 1 / 2 / 3 后按回车: 
if "%choice%"=="1" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_virtual_display.ps1" -Action enable
) else if "%choice%"=="2" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_virtual_display.ps1" -Action disable
) else if "%choice%"=="3" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_virtual_display.ps1" -Action restart
)

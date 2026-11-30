@echo off
chcp 65001 >nul
title NexFlow Android & Google Play Store Builder (.APK e .AAB)
echo ====================================================================
echo    NexFlow Mobile & Tablet — Gerador Android / Google Play Store
echo    Package ID: br.com.nexbrand.nexflow (Celular e Tablet)
echo ====================================================================
echo.

cd /d "%~dp0"

echo [1/4] Verificando Node.js e instalando Capacitor Android...
call npm install
if not exist "android\" (
    echo Inicializando projeto Android nativo...
    call npx cap add android
)

echo.
echo [2/4] Sincronizando código-fonte, ícones e manifesto para Celular e Tablet...
call npx cap sync android
if exist "android-config\AndroidManifest.xml" (
    copy /Y "android-config\AndroidManifest.xml" "android\app\src\main\AndroidManifest.xml" >nul
)

echo.
echo [3/4] Escolha o que deseja gerar:
echo   1. Gerar .AAB (Android App Bundle assinado — formato oficial para publicar na Google Play Store)
echo   2. Gerar .APK (Instalador direto para testar no seu Celular e Tablet via cabo/WhatsApp/Drive)
echo   3. Abrir projeto no Android Studio
set /p OPT="Digite a opção [1, 2 ou 3, padrão 1]: "

if "%OPT%"=="3" (
    call npx cap open android
    goto :eof
)

cd android
if "%OPT%"=="2" (
    echo.
    echo [4/4] Compilando APK para instalação direta em Celular e Tablet...
    call gradlew.bat assembleDebug
    echo.
    echo ====================================================================
    echo  APK gerado em:
    echo  %~dp0android\app\build\outputs\apk\debug\app-debug.apk
    echo ====================================================================
) else (
    echo.
    echo [4/4] Compilando Android App Bundle (.AAB) para Google Play Store...
    call gradlew.bat bundleRelease
    echo.
    echo ====================================================================
    echo  AAB para Google Play Console gerado em:
    echo  %~dp0android\app\build\outputs\bundle\release\app-release.aab
    echo ====================================================================
)
cd ..
pause

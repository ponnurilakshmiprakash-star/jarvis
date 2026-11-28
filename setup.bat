@echo off
cd /d "%~dp0"
echo Setting up JARVIS...
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
echo.
echo Downloading the offline "Hey Jarvis" wake-word model...
python -c "import openwakeword.utils as u; u.download_models(['hey_jarvis_v0.1'])"
echo.
echo Downloading offline speech recognition (used while the internet is down, about 470 MB)...
python -c "import voice; voice.download_offline_stt()"
echo.
echo Downloading the voice ID model (tells your voice from other people's, about 30 MB)...
python -c "import voiceid; voiceid.download_model()"
echo Downloading the face detector for auto-lock (only used if you turn auto-lock on)...
python -c "import presence; presence.download_model()"
echo Downloading the natural offline voice (Piper, about 63 MB)...
python -c "import piper_voice; piper_voice.download()"
echo Downloading the hand-gesture model (only used if you turn gestures on, about 8 MB)...
python -c "import gestures; gestures.download_model()"
echo.
echo Setting up the offline brain (a small AI that runs on this laptop while the internet is down)...
where ollama >nul 2>nul
if errorlevel 1 if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" set "PATH=%LOCALAPPDATA%\Programs\Ollama;%PATH%"
where ollama >nul 2>nul
if errorlevel 1 (
    echo   Ollama isn't installed, so JARVIS will have no offline brain. To add one, install it from
    echo   https://ollama.com/download ^(or: winget install Ollama.Ollama^) and run setup.bat again.
) else (
    ollama pull qwen3.5:4b
    ollama create jarvis-local -f models\jarvis-local.Modelfile
)
echo.
echo Done. Double-click start_jarvis.bat to launch JARVIS.
echo It will then start by itself whenever you log in to Windows (untick "Start with Windows" to stop that).
pause

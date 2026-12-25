@echo off
rem Double-click once to put the Karigar icon on the desktop.
set "APP_ROOT=%~dp0"
"%APP_ROOT%.venv\Scripts\python.exe" "%APP_ROOT%app\icon.py" || goto :failed
powershell -NoProfile -Command "$ErrorActionPreference = 'Stop'; $r = $env:APP_ROOT; $d = [Environment]::GetFolderPath('Desktop'); $l = (New-Object -ComObject WScript.Shell).CreateShortcut($d + '\Karigar.lnk'); $l.TargetPath = $r + '.venv\Scripts\pythonw.exe'; $l.Arguments = [char]34 + $r + 'app\desktop.py' + [char]34; $l.WorkingDirectory = $r; $l.IconLocation = $r + 'app\karigar.ico'; $l.Save()" || goto :failed
echo Karigar is on your desktop.
pause
exit /b
:failed
echo Could not create the icon. See the message above.
pause

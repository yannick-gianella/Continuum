# Build standalone Windows executable for Continuum
python -m pip install pyinstaller
pyinstaller --onefile --name Continuum --paths src launch_app.py
Write-Host "Build completed: dist\Continuum.exe"

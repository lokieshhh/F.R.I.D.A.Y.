Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant\electron-popup"
WshShell.Run """C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant\electron-popup\node_modules\electron\dist\electron.exe"" .", 1, False
WScript.Sleep 2200
WshShell.CurrentDirectory = "C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant"
WshShell.Run """C:\Users\Lokesh\.gemini\antigravity\scratch\local-assistant\.venv\Scripts\pythonw.exe"" main.py", 0, False

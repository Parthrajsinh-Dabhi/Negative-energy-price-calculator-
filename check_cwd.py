import subprocess, sys
result = subprocess.run([
    sys.executable, '-c', 
    'import os; print("CWD:", os.getcwd()); from pathlib import Path; p=Path("live_data_cache.pkl"); print("EXISTS:", p.exists()); print("ABS:", p.resolve())'
], capture_output=True, text=True)
print('STDOUT:', result.stdout)
print('STDERR:', result.stderr)
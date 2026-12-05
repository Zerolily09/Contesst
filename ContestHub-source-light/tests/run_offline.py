"""ContestHub offline smoke: Git Bash dùng py.exe hoặc python tests/run_offline.py."""
import subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
r = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py', '-v'], cwd=ROOT)
sys.exit(r.returncode)

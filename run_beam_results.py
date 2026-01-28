#!/usr/bin/env python3
"""Run submission_tests for each beam workspace and print slot|cycles|correct.
Uses temp copy of workspace perf_takehome over root so submission_tests loads it."""
import subprocess, re, os, shutil, tempfile

root = '/Users/alexjerpelea/original_performance_takehome'
os.chdir(root)
orig = os.path.join(root, 'perf_takehome.py')
slots = [f'p{p}_i{i}' for p in range(3) for i in range(5)]
for s in slots:
    ws = os.path.join(root, 'beam_search', 'workspace', s, 'perf_takehome.py')
    backup = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', suffix='.py', delete=False, dir=root) as f:
            backup = f.name
        shutil.copy(orig, backup)
        shutil.copy(ws, orig)
        r = subprocess.run(['python', 'tests/submission_tests.py'], capture_output=True, text=True, cwd=root, timeout=45)
        out = r.stdout + r.stderr
    except Exception as e:
        print(f'{s}|ERR:{e}|?')
        out = ''
    finally:
        if backup and os.path.exists(backup):
            shutil.copy(backup, orig)
            os.remove(backup)
    if not out:
        continue
    m = re.findall(r'CYCLES:\s*(\d+)', out)
    cycles = m[-1] if m else 'FAIL'
    correct = 'WRONG' if 'Incorrect output values' in out else 'OK'
    print(f'{s}|{cycles}|{correct}')

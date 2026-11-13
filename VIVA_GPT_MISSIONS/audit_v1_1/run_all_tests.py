#!/usr/bin/env python3
"""
Master test runner for VIVA v1.1 audit - all FIXes and sections
Exit code 0 if all PASS, 1 if any FAIL (as required)
"""
import subprocess, sys, pathlib, os

test_dir="/home/user/audit_v1_1/tests"
files=sorted([f for f in os.listdir(test_dir) if f.startswith("test_") and f.endswith(".py")])

print("="*70)
print("VIVA v1.1 AUDIT - Running all independent tests")
print("="*70)
failed=[]
passed=[]
for fname in files:
    path=os.path.join(test_dir,fname)
    print(f"\n{'='*70}\nRunning {fname}\n{'='*70}")
    result=subprocess.run([sys.executable, path], capture_output=False)
    if result.returncode==0:
        passed.append(fname)
        print(f"✓ {fname} PASSED")
    else:
        failed.append(fname)
        print(f"✗ {fname} FAILED (exit {result.returncode})")

print("\n"+"="*70)
print(f"SUMMARY: {len(passed)} passed, {len(failed)} failed out of {len(files)}")
for f in passed: print(f"  PASS: {f}")
for f in failed: print(f"  FAIL: {f}")
if failed:
    print("\nOverall: FAIL - Some tests failed, audit reports PARTIALLY FIXED or NOT FIXED")
    sys.exit(1)
else:
    print("\nOverall: PASS - All FIXes verified")
    sys.exit(0)

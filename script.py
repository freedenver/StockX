import subprocess
import os

# Try using subprocess to avoid the shell wrapping issue
path = r"d:\python\stockx\docs"
cmd = ['dir', '/b/s', path]
result = subprocess.run(cmd, capture_output=True, text=True, cwd=r"d:\python\stockx")
if result.stdout:
    for line in result.stdout.strip().split('\n'):
        if line.endswith('.md'):
            print(line)
else:
    print("STDERR:", result.stderr)
    # Try alternative
    cmd2 = ['dir', path]
    result2 = subprocess.run(cmd2, capture_output=True, text=True)
    print(result2.stdout)
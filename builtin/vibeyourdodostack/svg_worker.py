"""Trusted rasterization worker; accepts only parent-validated SVG on stdin."""
import resource
import sys
resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
import resvg_py
content = sys.stdin.buffer.read(512*1024+1)
if len(content) > 512*1024:
    raise SystemExit(1)
sys.stdout.buffer.write(resvg_py.svg_to_bytes(svg_string=content.decode('utf-8'), width=int(sys.argv[1]), height=int(sys.argv[2])))

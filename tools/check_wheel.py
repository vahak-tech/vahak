"""Build the vahak server wheel and verify its packaged assets and isolation."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHECK = """
import importlib.util
assert not importlib.util.find_spec("vahan"), "the server must not depend on vahan"
from pathlib import Path
import vahak.app, vahak.cli
package = Path(vahak.app.__file__).parent
assert (package / "services" / "data" / "public_suffix_list.dat").is_file()
assert (package / "dashboard" / "static" / "index.html").is_file(), "build the dashboard first"
assert len(list((package / "migrations" / "versions").glob("0*.py"))) == 13
"""


def run(*argv, **kwargs):
    done = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    if done.returncode:
        sys.exit(f"failed: {' '.join(map(str, argv))}\n{done.stdout}\n{done.stderr}")
    return done.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=f"{sys.version_info[0]}.{sys.version_info[1]}")
    parser.add_argument("--find-links", type=Path, help="Extra wheel folder (e.g. vahak-protocol)")
    args = parser.parse_args()
    if not (ROOT / "src/vahak/dashboard/static/index.html").is_file():
        sys.exit("Build the dashboard first: cd dashboard && npm ci && npm run build")
    work = Path(tempfile.mkdtemp(prefix="vahak-wheel-"))
    try:
        wheels = work / "wheels"
        run("uv", "build", "--wheel", "--out-dir", wheels, cwd=ROOT)
        env = work / "env"
        run("uv", "venv", "--seed", "--python", args.python, env)
        python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        wheel = next(wheels.glob("vahak-*.whl"))
        extra = ["--find-links", str(args.find_links)] if args.find_links else []
        run(python, "-m", "pip", "install", "--quiet", *extra, str(wheel), cwd=work)
        run(python, "-I", "-c", CHECK, cwd=work)
        run(env / python.parent.name / "vahak", "--help", cwd=work)
        print(f"ok  vahak installs alone on Python {args.python}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()

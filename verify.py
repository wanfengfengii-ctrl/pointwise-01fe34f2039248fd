"""Run the ordinary regression and the practice handout requests from the repository root."""
import subprocess
import sys


STEPS = (
    ("check_project.py",),
    ("practice_cases.py", "original"),
    ("practice_cases.py", "practice"),
)


def main() -> int:
    for argv in STEPS:
        print(f'==> {" ".join(argv)}', flush=True)
        code = subprocess.call([sys.executable, "-B", *argv])
        if code != 0:
            print(f'FAILED {" ".join(argv)} exit={code}', file=sys.stderr)
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

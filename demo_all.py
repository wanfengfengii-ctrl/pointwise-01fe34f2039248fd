"""Run the original working-day demo and the practice handout demo in sequence."""
import demo
import practice_demo


def main() -> int:
    demo.main()
    practice_demo.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

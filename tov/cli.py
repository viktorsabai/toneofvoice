"""Проверка голоса без Telegram.

    python -m tov.cli "наговоренная мысль" --mode g --seconds 30
    python -m tov.cli --file мысль.txt --mode b --dry-run   # показать промпт, без вызова модели
"""
from __future__ import annotations

import argparse
import sys

from . import config, spec
from .generate import Writer, anthropic_llm
from .store import Store

USER_ID = 0  # локальный пользователь CLI


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tov")
    p.add_argument("thought", nargs="?", help="мысль текстом")
    p.add_argument("--file", help="файл с мыслью")
    p.add_argument("--mode", choices=list(spec.MODES), default="g")
    p.add_argument("--seconds", type=int, choices=list(spec.DURATIONS), default=30)
    p.add_argument("--avoid", action="append", default=[], help="файл с прошлой версией (можно несколько)")
    p.add_argument("--dry-run", action="store_true", help="напечатать промпт и выйти")
    args = p.parse_args(argv)

    if args.file:
        thought = open(args.file, encoding="utf-8").read()
    elif args.thought:
        thought = args.thought
    else:
        p.error("нужна мысль текстом или --file")

    settings = config.load()
    store = Store(settings.db_path)
    avoid = [open(path, encoding="utf-8").read() for path in args.avoid]

    if args.dry_run:
        system = spec.build_system_prompt(
            settings.spec_dir,
            args.mode,
            store.list_marks(USER_ID, "own"),
            store.list_marks(USER_ID, "foreign"),
        )
        user = spec.build_user_message(thought, args.seconds, settings.words_per_second, avoid)
        print("=== SYSTEM ===\n" + system + "\n\n=== USER ===\n" + user)
        return 0

    writer = Writer(anthropic_llm(settings.anthropic_model), settings, store)
    result = writer.generate(USER_ID, thought, args.mode, args.seconds, avoid or None)
    print(result.text)
    if result.missing_facts:
        print("\nНужны факты:", *result.missing_facts, sep="\n- ")
    if result.why:
        print(f"\nПочему так: {result.why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

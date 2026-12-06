#!/usr/bin/env python3
"""Run the startup and watcher integration tests."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.watch_startup import main


if __name__ == '__main__':
    main()

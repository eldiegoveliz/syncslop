#!/usr/bin/env python3
"""Queue one signed update through the monitor's local administrator socket."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitor import request_local_update


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('device', choices=('laptop', 'phone'))
    parser.add_argument('--socket', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(request_local_update(args.socket, args.device), sort_keys=True))


if __name__ == '__main__':
    main()

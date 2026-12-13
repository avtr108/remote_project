#!/usr/bin/env python3
"""Cron entry point: weather report, mode "weekend". See weather.py."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from weather import main  # noqa: E402

sys.exit(main(["--mode", "weekend"] + sys.argv[1:]))

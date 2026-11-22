#!/usr/bin/env python3
"""Start the downloader with the familiar ``python main.py`` command."""

import sys

from podcast_downloader.cli import main

if __name__ == "__main__":
    sys.exit(main())

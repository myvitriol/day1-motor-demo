"""day1-motor-demo entry point.

usage:
  python run.py                                  # mic capture + web UI (demo laptop)
  python run.py --source file --file normal_07   # rehearse with a generated example run, no mic needed
  python run.py --library /path/outside/repo     # also list real recordings (WAV/FLAC) as L01, L02, ...
  python run.py --selftest                       # headless check: engine on the selftest set + one real-path recording
"""
from app.main import main

if __name__ == "__main__":
    main()

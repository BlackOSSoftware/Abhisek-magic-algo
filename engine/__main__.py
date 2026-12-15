"""Run standalone engine process: python -m engine"""

from __future__ import annotations

import signal
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.loop import LiveEngine
from shared.config import ensure_data_dir, load_settings
from store.db import init_db
from store.writer import EventWriter


def main() -> None:
    settings = load_settings()
    ensure_data_dir(settings)
    init_db(settings.db_path)
    writer = EventWriter(settings.db_path)
    writer.start()
    engine = LiveEngine(settings=settings, writer=writer)

    def _stop(*_args):
        engine.stop()
        writer.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    engine.start_background()
    print(f"[engine] running symbol={settings.symbol} magic={settings.magic}", flush=True)
    while True:
        time.sleep(1.0)


if __name__ == "__main__":
    main()

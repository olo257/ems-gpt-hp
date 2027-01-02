"""Remember which shared-temperature recoveries an archived A batch consumed."""
import json
from pathlib import Path
from uuid import UUID

from .learning_spool import _atomic_json


class ForecastCheckpoint:
    def __init__(self, path="/data/hp-forecast-checkpoint-v1.json"):
        self.path = Path(path)

    def load(self, forecast_id):
        if not self.path.exists():
            return None
        if self.path.stat().st_size > 1024:
            raise ValueError("forecast checkpoint too large")
        entry = json.loads(self.path.read_text())
        if entry["version"] != 1 or entry["forecast_id"] != forecast_id:
            return None
        count = entry["shared_outdoor"]
        if type(count) is not int or count < 0:
            raise ValueError("invalid shared recovery count")
        return count

    def save(self, forecast_id, count):
        if str(UUID(forecast_id)) != forecast_id or type(count) is not int or count < 0:
            raise ValueError("invalid forecast checkpoint")
        _atomic_json(self.path, {"version": 1, "forecast_id": forecast_id, "shared_outdoor": count})

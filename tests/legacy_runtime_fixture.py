"""Exercise the former HTTP stack only against the tests' disposable fixture databases."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import runtime

if __name__ == "__main__":
    runtime.request_handler = runtime.legacy_request_handler
    runtime.serve()

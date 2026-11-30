import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from brag.evaluate.lab.competition_exam import read_json  # noqa: E402
from brag.evaluate.lab.corpus import digest  # noqa: E402
from brag.evaluate.lab.policy_registry import policy_fingerprint  # noqa: E402

value = read_json(sys.argv[2])
print(policy_fingerprint(value) if sys.argv[1] == "policy" else digest(value))

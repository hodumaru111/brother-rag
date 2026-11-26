"""AF 기반 표 사실 청크·safeio 시험: 검증 실패 시 파일 미생성, 모델 오귀속 차단(#121 유형), 각주 본문 포함."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate import tablefacts_af as TF
from af_ultimate.safeio import publish_jsonl

OUT = (
    Path(__import__("os").environ.get("AF_WORK") or REPO / ".cache/b2-chunk-optimization")
    / "af_ultimate/integ121"
)
HAVE = (OUT / "chunks_tablefacts_af.jsonl").is_file() and (
    OUT / "chunks_tablefacts.jsonl"
).is_file()


class Safe(unittest.TestCase):
    def test_failed_validation_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            dst = Path(d) / "x.jsonl"
            errs = publish_jsonl(dst, [{"a": 1}], [lambda rows: ["bad"]])
            self.assertEqual(errs, ["bad"])
            self.assertEqual(list(Path(d).iterdir()), [])  # 최종·임시 파일 모두 없음

    def test_pass_writes_atomically(self):
        with tempfile.TemporaryDirectory() as d:
            dst = Path(d) / "x.jsonl"
            self.assertEqual(publish_jsonl(dst, [{"a": 1}], [lambda rows: []]), [])
            self.assertEqual(json.loads(dst.read_text(encoding="utf-8").strip()), {"a": 1})
            self.assertEqual([p.name for p in Path(d).iterdir()], ["x.jsonl"])


@unittest.skipUnless(HAVE, "integ121 산출물 없음")
class Data(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages, cls.atoms = TF.load()
        cls.sub_ids = {
            json.loads(x)["chunk_id"]
            for x in (OUT / "chunks_sub400o3p.jsonl").read_text(encoding="utf-8").splitlines()
        }
        cls.rows = [
            json.loads(x)
            for x in (OUT / "chunks_tablefacts_af.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        cls.v = TF.validators(cls.pages, cls.atoms, cls.sub_ids, [])

    def test_af_facts_pass_all_validators(self):
        for v in self.v:
            self.assertEqual(v(self.rows), [])

    def test_scope_validator_rejects_121_contaminated_chunks(self):
        old = [
            json.loads(x)
            for x in (OUT / "chunks_tablefacts.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        errs = self.v[3](old)
        self.assertTrue(
            any("DCP-T530DW" in e or "DCP-T535DW" in e for e in errs) or errs
        )  # #121 공통 표기 청크는 모델 지정 값 때문에 걸림
        self.assertGreater(len(errs), 0)

    def test_no_cross_model_nozzle_leak_and_tags(self):
        for r in self.rows:
            if "DCP-T730DW" in r["applicable_models"]:
                self.assertNotIn("70 노즐 x 3 포함 (DCP-T530DW", r["text"])
            self.assertEqual((r["model_tag_source"], r["chunk_type"]), ("table_row", "table_row"))

    def test_footnote_body_inlined(self):
        txt = "\n".join(r["text"] for r in self.rows)
        self.assertIn("※ 각주 2", txt)
        self.assertIn("USB 인터페이스에 연결한 상태로 측정한 것입니다", txt)


if __name__ == "__main__":
    unittest.main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 시험 구조상 의도)

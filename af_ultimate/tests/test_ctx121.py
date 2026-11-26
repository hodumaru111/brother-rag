"""#121 어댑터(ctx121) 시험: ID·쪽·모델 보존, 본문만 줄어듦, 질문별 근거 수 식. #121 소스가 없으면 건너뜀."""

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate import ctx121
from af_ultimate.assembler import Unit

try:  # #121 소스(brag.generate.select)가 현재 소스에 있거나 AF_INTEG121 로 지정되면 실행
    ctx121.load_select()
    HAVE = True
except ImportError:
    HAVE = False


class T(unittest.TestCase):
    def test_adaptive_k_formula(self):
        self.assertEqual([ctx121.adaptive_k(n) for n in (0, 1, 2, 3, 9)], [2, 2, 4, 5, 5])
        self.assertEqual(ctx121.adaptive_k(1, per=2, lo=4, hi=8), 4)

    @unittest.skipUnless(HAVE, "#121 소스(brag.generate.select) 없음 — AF_INTEG121 지정 필요")
    def test_apply_select_keeps_identity_and_shrinks_text(self):
        from brag.schemas import Chunk

        text = "\n".join(f"줄{i} 내용 항목{i}" for i in range(60))
        import json

        d0 = (
            Path(__import__("os").environ.get("AF_WORK") or REPO / ".cache/b2-chunk-optimization")
            / "D0-baseline/chunks.jsonl"
        )
        if not d0.is_file():
            self.skipTest("D0 청크 없음")
        row = json.loads(d0.read_text(encoding="utf-8").splitlines()[0])
        c = Chunk.model_validate(row).model_copy(
            update={
                "chunk_id": "inkjet_ko:p0001:0001",
                "text": text,
                "applicable_models": ["DCP-T830DW"],
            }
        )
        u = Unit(chunk=c)
        (v,) = ctx121.apply_select([u], ["항목7 내용"], max_chars=200, by_rank=(200,))
        self.assertEqual(
            (v.id, v.chunk.page_start, v.chunk.applicable_models),
            (u.id, c.page_start, ["DCP-T830DW"]),
        )
        self.assertLessEqual(len(v.chunk.text), 220)
        self.assertLess(len(v.chunk.text), len(text))
        self.assertIn("항목7", v.chunk.text)
        self.assertEqual(u.chunk.text, text)  # 원본 불변


if __name__ == "__main__":
    unittest.main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 시험 구조상 의도)
